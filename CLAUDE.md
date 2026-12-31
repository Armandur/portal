# Portal - kodbasbeskrivning för Claude

Tjänsteportal för den delade dev-VM:en ubuntu-ai. Sanningskällan för vilka
portar/tjänster som körs. Kör själv på port 8890 (host 0.0.0.0).

## Stack

- Python 3.12, FastAPI, uvicorn. Beroenden hanteras med uv (`uv sync`).
- Rå sqlite3 (inte SQLAlchemy - litet lokalt verktyg). DB i `data/portal.db`,
  i WAL-läge (sätts av `init_db`) med `database.BUSY_TIMEOUT` som väntan för
  skrivare. Kopiera aldrig filen med `cp`, då saknas det som ligger i `-wal`.
  Använd `VACUUM INTO` eller backup-API:t.
- Jinja2 för serverrenderad dokumentationsvy, python-markdown
  (extensions: fenced_code, tables) för rendering. Delade .md-filer renderas
  också (extensions: tables, fenced_code, toc, codehilite) med Pygments-
  syntaxfärgning och saneras med nh3 (rå-HTML i källan tas bort).
- Frontend: vanilla JS utan bundler + self-hostad Pico CSS (`pico.min.css`)
  som basstil, egen `tokens.css` ovanpå för identitet (accent, statusbadges,
  kort-grid). Semantisk HTML (article/hgroup/section). Ljust/mörkt läge via
  prefers-color-scheme (ingen data-theme; tokens har mörka statusvarianter).
- Ingen auth (internt verktyg på privat nät). Inga IP-loggar.

## Filstruktur

- `app/main.py` - app-instans, lifespan (init_db, liggarimport,
  självregistrering, liggarskrivning), router-registrering. Swagger på
  /api/docs (inte /docs - den sökvägen används av dokumentationsvyn).
- `app/config.py` - sökvägar, portar, TTL. Allt överridbart via env
  (se .env.example).
- `app/database.py` - schema, init_db() med ALTER TABLE-guard-mönster
  (`_ensure_column`) och CRUD för services, reservations och themes.
- `app/delningar.py` - lagrar delningar i tabellen `shares` och filer i
  `data/shares/<uid>/`. Hanterar filbyten, slutdatum och städning.
- `app/ollama.py` - växlaren: vilken modellserver projekten pratar med.
  Varje endpoint har en tjänsttyp (`ollama`, `whisper`) och varje typ har
  en egen aktiv rad. `GET /api/ollama/active` svarar bara med ollama, andra
  typer läses på `/api/ollama/active/{typ}`. CRUD mot `ollama_endpoints`,
  seedning av tervo2, och `probe()` som frågar en ollama-endpoint om den
  lever (andra typer sonderas inte). Läsvägen (`get_active`) rör aldrig nätverket -
  varje LLM-anrop i varje projekt passerar den. Här ligger också de
  rådgivande anspråken (`gor_ansprak`/`las_ansprak`/`slapp_ansprak`), med
  samma hållning som `arbetar`: de spärrar inget, de visar vem som kör och
  hur länge, och de upphör av sig själva. Anspråken sitter på värden
  (tabellen `ollama_vardar`), inte på endpointen. Varje endpoint pekar på en
  värd (`vard`, default namnet), så ollama och whisper på samma maskin delar
  anspråk. API:t tar fortfarande endpointnamnet och slår upp värden.
  `_flytta_ansprak_till_vard()` i database.py flyttar levande anspråk från
  de gamla kolumnerna på endpointraden, som ligger kvar oanvända.
- `app/modelljobb.py` - förlopp, beräknad sluttid och previews för
  körningar mot modeller (visas på /datorkraft). Klienten skickar hela jobbets läge
  som ögonblicksbild (`PUT /api/modelljobb/{uuid}`). En rapport med äldre
  `skickad` än den sparade avvisas tyst, och `klar` går aldrig tillbaka till
  falskt. Kontroll, anspråk och skrivning sker under samma skrivlås, så
  `ollama`-funktionerna tar anslutningen som argument där. Portalen flyttar
  klientens tider med skillnaden mellan klockorna. Jobb mot en endpoint i
  växlaren (namn eller URL) tar och förlänger dess anspråk vid varje
  rapport och släpper det när jobbet blir klart, men bara om jobbet självt
  tog det. Anspråket gäller endpointens värd. Previews: löpande (12 per spår) och jämförelse (30 per spår, egen
  kvot så de inte trängs undan). En preview har delarna indata och svar,
  var och en med text och/eller bild, och svaret har formatet text eller
  json. Så ryms bildtolkning, textjobb och bildgenerering i samma vy. Jobbet
  kan bära en prompt, och ett spår kan ha en egen. Bilder bara JPEG/PNG/WebP enligt magiska
  bytes, sparas i `data/modelljobb/<uuid>/`. Jobb tysta i 7 dagar städas.
  `app/modelljobb_notis.py` skickar ntfy-notis (topic `svc_modelljobb`)
  när ett jobb som pågått längre än `PORTAL_MODELLJOBB_NOTIS_EFTER_MIN`
  (2 min) blir klart, avbryts, tystnar eller överges, en gång per
  övergång (`notis_lage` i jobbraden). Tyst och övergivet hittas av en
  vakttråd som går varje minut. Token läses från `~/.config/portal/ntfy.env`
  via `EnvironmentFile` i unit-filen. Saknas den skickas inga notiser.
  Fjärrjobb ger aldrig notiser.
  Routes i `app/routes/modelljobb.py`, jobbkorten i `static/modelljobb.js` och
  `modelljobb.css`.
- `app/fjarrjobb.py` - fjärrjobb, alltså modelljobb med fältet `fjarr` (från
  kommandot gpu-jobb). Här ligger brytaren per dator (tabellen
  `fjarrjobb_brytare`, av från början), avbrott och en kö per dator.
  En adress eller klient utan datornamn menar rasmus-dator3. Okänd dator,
  eller en som inte tar emot fjärrjobb, räknas som avslagen.
  Jobben ligger kvar i `modelljobb`, i kolumnerna `fjarr`, `avbryt_begard`
  och `konr`. Skickar klienten `fjarr` får den `styr` i svaret på sin PUT:
  `avbryt`, `brytare_pa` och `forst_i_kon`. **Portalen stoppar aldrig ett
  jobb.** Den sparar begäran, och klienten läser den och stoppar själv.
  Turordningen är `konr`, som sätts när jobbet först hörs av. Starttiden
  duger inte, den räknas om vid varje rapport. Ett köande jobb som tigit i
  två minuter håller ingen plats. Ett köande jobb tar inte heller något
  anspråk. Ett fjärrjobb som tigit i fem minuter (`AVSLUTAT_TYST_SEKUNDER`)
  visas som avslutat och kommer tillbaka om det hör av sig. Övriga modelljobb
  har kvar sex timmar.
  Routes i `app/routes/fjarrjobb.py` (`/api/fjarrjobb/brytare` och
  `/dator`, båda med `?dator=`) och `POST /api/modelljobb/{uuid}/avbryt`. Brytaren och avbrott
  går genom `kraver_eget_ursprung`, som jämför Origin med Host inklusive
  port. Nya styrande routes på sidan ska ha samma spärr. Sidans del ligger
  i `static/fjarrjobb.js`. Den och `modelljobb.js` bygger allt som DOM-noder
  med `mjEl`, aldrig med innerHTML.
- `app/lan.py` - lån av kärnor, minne och grafikminne (tabellen `lan`), så att
  flera jobb kör samtidigt. Taket står i datorregistret (`lan_*`). Portalen
  beviljar i samma transaktion som jobbets rapport sparas, och håller
  anspråket i växlaren så länge något lån har grafikminne. Lånet är en plan,
  datorns egen kontroll i fjarrjobb är spärren. Avtalet och turordningen
  står i fjarrjobbs `docs/portal-kontrakt.md`.
- `app/val.py` - valet av dator för ett jobb med `fjarr.val`, som rena
  funktioner utan databas och klocka. Ingen språkmodell. `lan.py` anropar dem
  under rapportens skrivlås. `app/kortid.py` sparar tidigare körtider per sort
  och dator. Prov i `tests/test_val.py`, som går via routerna.
- `app/egenlast.py` - belastning och ledigt minne på ubuntu-ai, där portalen
  kör. Är gränsen nådd får inget jobb nytt lån där, och väntetexten och kortet
  säger varför. Gränserna är desamma som i fjarrjobbs `datorer.toml`.
- `app/hemmakrav.py` - kraven för en dator som lämnar hemmet (rasmus-laptop3):
  hemma, laddare ansluten och låst i tio minuter. Frågar i bakgrunden, aldrig
  under skrivlåset, och bara när ett jobb kan använda datorn eller kortet
  visas med brytaren på. Ett nej gäller i fyra minuter, så frågorna inte håller
  datorn vaken. `lan.py` anropar den på samma ställen som `egenlast`. Samma
  regler finns i fjarrjobbs `krav.py`, så ändra båda. Datorn står i
  `URKOPPLADE` tills Rasmus har provat och sagt ja. Prov i
  `tests/test_hemmakrav.py`.
- `app/datorer.py` - datorregistret (tabellen `datorer`). **Koden är
  sanningen:** `_DATORER` skrivs in vid start, och ingen route får lägga till
  en dator eller ändra ssh-alias, maskinvara, tillåten data eller om den tar
  emot jobb, eftersom portalen saknar inloggning. En modellserver hör till
  datorn i sitt fält `vard`. Värdar utan rad visas med sina tjänster.
  ubuntu-ai är inkopplad sedan 31 december 2026. En dator i `URKOPPLADE`
  har ingen rad, inget kort och får inga jobb.
- `app/datorlage.py` - processor, minne och grafikkort över ssh, bara
  läsande, en fråga åt gången och 12 s cache per dator. Kommandot förutsätter
  Windows. Bara datorer med `ssh_alias` frågas, så tervo2 får aldrig ssh.
- `app/datorkraft.py` och `app/routes/datorkraft.py` - `/api/datorkraft`
  (datorer, tjänster, jobb, anrop). Delar kod med `/api/modelljobb`,
  `/api/ollama` och `/api/fjarrjobb`, som svarar oförändrat. Alla ändrande
  routes har `kraver_eget_ursprung`.
- `app/jobblista.py` - `GET /api/datorkraft/jobb`: alla pågående och de tio
  senaste avslutade. Äldre hämtas med `fore_senast` och `fore_uuid`. Filtret
  gäller de avslutade och sker i SQL. Sidan hämtar listan var femte sekund, så
  lägg inte till fält som växer med antalet jobb. `/api/modelljobb` ger allt.
- `app/anropsraknare.py` - räknar anrop till de gamla adresserna per mönster,
  dag och klientnamn (`X-Klient`, annars User-Agent utan version). Samlar i
  minnet och skriver var 60:e sekund till `anrop_gamla`, aldrig per anrop.
  Inga IP-adresser. Läses på `GET /api/datorkraft/anrop`.
- Sidan `/datorkraft` - `templates/datorkraft.html`, `static/datorer.js`
  (datorkorten), `modelljobb.js` och `fjarrjobb.js` (jobbkorten),
  `datorkraft.js` (hämtning och omritning) och `datorkraft.css`. Startsidans
  Korten byts bara när de har ändrats (`mjSynka`, noderna paras på
  `data-id`). Rita därför aldrig en lista med `replaceChildren`. `#uuid` i
  adressen visar det jobbet, oavsett ålder. Inga `prompt`, `confirm` eller
  `alert`: frågor ställs i dialoger på sidan. Startsidans
  sammanfattning ritas av `static/ollama.js`. `/modelljobb` leder dit
  (`routes/datorkraft_sidor.py`).
- `app/beslut.py` - beslutsvyer (/beslut): Rasmus svarar per kort, agenten
  svarar under. Egna tabeller (`beslut_vyer`, `beslut_kort`, `beslut_svar`).
  Definitionen har beslutsvy-skillens `.beslut.json`-form och valideras i
  `app/routes/beslut.py`. Ett kort är ja/nej eller flerval med exakt ett
  rekommenderat alternativ. Svaren följer kortets id, inte texten
  (tvärtom mot testlistorna), och ett kort som ändrats efter svaret flaggas.
  `close` kommenterar tasken via `testruns.kommentera_task`. Sidan ritas i
  `static/beslut.js` med textContent, aldrig innerHTML. Knappen Skicka till
  agenten sätter `skickad_at`. `svc beslut vanta` hör av sig på
  `/lyssnar` och avslutas när tiden ändras, så agentens bakgrundskommando
  väcker sessionen. `lyssnar_at` äldre än 20 s betyder att ingen lyssnar.
- `app/stadning.py` - städförslag på `/stadning`. Portalen sparar första
  observationen nere i `services.nere_sedan` och nollställer den vid återkomst.
  Portalen läser driftläget vid sidbesök och en gång per minut. Den jämför
  postens version och kontrollerar driftläget före varje ändring på sidan.
  Portalen tar bort registerposter och skriver om liggaren.
- `app/ports.py` - `ss -tlnp`-skanning (subprocess), ledig-port-logik,
  statusbedömning, reservationsstädning.
- `app/ledger.py` - genererar och importerar
  `~/.claude/running-services.md`.
- `app/routes/api.py` - JSON-API (/api/...), inkl. tema-endpoints
  (/api/themes; `.../tokens.css` serverar
  rå text/css), start/stopp av portalinstallerade systemd-tjänster
  (/api/services/{name}/start|stop) och testsessioner (/api/test-sessions,
  /api/test/{slug}...).
- `app/routes/ollama.py` - växlarens API (/api/ollama/...). Klientkontraktet
  är `GET /active`, som svarar `{name, url}`. Hälsokollen ligger separat på
  `/endpoints?probe=1` och körs parallellt så en nedsläckt maskin inte lägger
  sin timeout ovanpå de andras.
- `app/routes/pages.py` - kortvyn (/), tema-buildern (/tema),
  dokumentationsvyn (/docs/{name}) och testlistorna (/test, /test/{slug}).
- `app/routes/delningar.py` - delningslistan (/delningar), delade filer
  (/share/{uid}/{filnamn}) och delningarnas API (/api/shares).
- `app/share_render.py` - renderar delade .md-filer till självbärande,
  sanerade HTML-läsvyer (inline CSS med portalens palett). render_text_page
  finns för framtida .txt.
- `app/backlog.py` - read-only läsvy mot backlog-verktyget (mazen160/backlog).
  Skalar ut till `backlog task list --json` (stabilt gränssnitt, aldrig rå
  SQLite), kort cache, robust felhantering. Portalen äger inga todos - backlog
  skriver, portalen visar (/api/todos, Todos-sektionen på förstasidan).
  Returnerar bara räknare per projekt, ingen task-detalj (se designbeslutet
  om todo-överblicken).
- `app/logs.py` - loggkälleresolution och live-strömning för
  GET /api/services/{name}/logs (SSE).
- `app/supervisor.py` - systemd user-styrning: unitnamnsvalidering
  (`valid_systemd_unit`), ägarskapsgrind (`portal_managed_systemd_unit`,
  letar `X-Portal-Managed=true` i unit-filen), `systemctl --user is-active`
  batchat för statuskolumnen och start/stopp.
- `app/testruns.py` - testsessioner: schema (test_sessions/test_items),
  markdown-parsning av numrerade punkter, statussättning och
  `close_session()` som skriver sammanfattningen som backlog-kommentar via
  CLI:t (aktör `ai:portal`).
- `app/templates/` - index.html (klientrenderad via fetch), docs.html,
  tema.html (tema-buildern; fristående sida, ej förstasidans layout),
  tests.html (alla testlistor) och test.html (en testlista att beta av;
  serverrenderad, statusar sätts via fetch).
- `app/static/` - pico.min.css (self-hostad Pico 2), tokens.css (portalens
  egen stil ovanpå Pico), utils.js (apiFetch, escapeHtml), app.js.
  `theme/` - tema-buildern: color.js (ren färgmatematik: konvertering,
  OKLCH, RYB-nyanswarp, harmoni, ljus->mörk-derivering, WCAG), builder.js
  (UI/preview/export/URL-state/iro-hjul), builder.css. `vendor/coloris/` -
  self-hostad Coloris-väljare, `vendor/iro/` - self-hostad iro.js (MPL-2.0)
  för färghjulet.
- `cli/modelljobb.py` - klienten för modelljobb (stdlib, Pillow om den
  finns). Projekten hämtar den via `GET /api/modelljobb/klient.py` och
  committar den själva. Höj `VERSION` vid ändringar i kontraktet.
- `cli/svc` - stdlib-only CLI mot API:t (fungerar utan venv). Utöver
  register/port/list även share/unshare/shares för fildelning,
  `install` (skriver systemd user-unit lokalt) och `test-session`
  (create/update/close/delete/list/show för testlistor).
- `deploy/portal.service` - systemd user unit (primär driftväg).
- `install.sh` - uv sync + unit-installation + svc-symlink. Idempotent.
- `Dockerfile` - reservspår, kräver --network host --pid host.

## Designbeslut

- **Portalen är master för liggaren.** `~/.claude/running-services.md`
  skrivs om från DB efter varje mutation (create/update/delete) och vid
  appstart. Vid appstart importeras först rader vars port inte finns i DB
  (gamla manuella flöden tappas inte); DB vinner vid konflikt.
- **Reservations-TTL 15 minuter.** Reservationer äldre än TTL ignoreras och
  städas vid nästa läsning. Registrering på en reserverad port tar bort
  reservationen.
- **Todo-överblick, inte todo-detaljvy.** Backlogs egen webb-UI (port 8004)
  är detaljvyn - portalen kan aldrig konkurrera med den och ska inte
  försöka. `/api/todos` ger därför bara räknare: en rad per backlog-projekt
  med öppna/pågående och en länk till `{BACKLOG_WEB_BASE}/?project=<alias>`
  (query-parametern sätter backlog webs globala projektfilter). Samma
  siffror visas som en kompakt rad längst ner på matchande projektkort.
  Alla backlog-projekt listas globalt, inte bara de med registrerad tjänst -
  merparten av todo-projekten har ingen tjänst och skulle annars försvinna.
  Ingen markdown-rendering eller sanering behövs längre i backlog.py.
- **Loggströmning (`GET /api/services/{name}/logs`).** SSE-ström med
  tjänstens logg. Källan resolveras i `app/logs.py:log_source` ur DB-raden:
  explicit `log_path` (absolut sökväg, satt med `svc register/update
  --log-file`) -> `tail -n N -F`, annars systemd-unit -> `journalctl --user
  -u <unit> -f`. Ingen loggkälla = 400 och `has_logs: false` i API:t, så
  kortet renderar ingen knapp. **Säkerhetsinvariant:** endpointen tar ett
  tjänstNAMN och slår upp sökväg/unit i DB - ingen klientlevererad sökväg
  når `open()`/`journalctl`. Läsning gatas med `valid_systemd_unit()`, INTE
  `portal_managed_systemd_unit()` (den gaten gäller start/stopp; att bara
  läsa loggen är lägre risk och gaten skulle utestänga units portalen inte
  installerat). Strömmen körs med `asyncio.create_subprocess_exec` - bara
  då hinner `finally`-städningen döda subprocessen när klienten kopplar
  ner; blockande readline i threadpool hänger kvar på en tyst logg.
  Ingen docker-gren: containrarna kör på TERVO2, inte här.
  Klientsidan lägger loggpanelen i en `<dialog>` UTANFÖR `#services`,
  eftersom kortvyn byter ut hela sin innerHTML var 30:e sekund och annars
  skulle slå sönder en öppen ström.
- **Statuslogik** (`app/ports.py:service_status`): för `kind == "systemd"`
  avgör unitens `is-active` först - aktiv ger "up" (eller "drift" om posten
  har en port som ingen lyssnar på), activating/deactivating ger
  "starting"/"stopping", inactive/failed ger "drift" när porten ändå lyssnar
  och annars "down", okänd status ger "unknown". Övriga poster: "docs" om
  posten saknar port (ren dokumentationspost); annars "up" om porten lyssnar
  och registrerad PID är okänd, ss-PID saknas (annan ägare) eller PID:erna
  matchar; "conflict" om porten lyssnar med annan känd PID; "down" annars.
- **Efemära poster städas automatiskt.** `clean_dead_ephemeral_services()`
  körs vid varje /api/services-läsning och tar bort poster med
  `kind == "ephemeral"` vars port inte lyssnar OCH vars PID är död
  (`os.kill(pid, 0)`; PermissionError räknas som levande, okänd PID som
  levande). Städningen hoppas över när ss-skanningen är opålitlig, så ett
  misslyckat `ss`-anrop aldrig raderar registret.
- **Portalinstallerade systemd-tjänster (`svc install`).** CLI:t skriver
  unit-filen lokalt (`~/.config/systemd/user/<projekt>.service`, override
  via `PORTAL_SYSTEMD_USER_DIR`) med markören `X-Portal-Managed=true`,
  kör `daemon-reload` (+ `enable` vid `--autostart`) och registrerar bara
  unitNAMNET i portalen - startkommandot skickas aldrig över HTTP.
  Kortvyn får en Starta/Stoppa-knapp som POST:ar
  /api/services/{name}/start|stop; endpointen kräver `kind == "systemd"`,
  giltigt unitnamn OCH `portal_managed_systemd_unit()` (portalen styr bara
  units den själv installerat - att bara LÄSA loggen har en lägre grind,
  se loggströmningen ovan).
- **Dokumentationsposter (port NULL).** En registrering utan port är en
  ren dokumentationspost och kräver docs_path eller docs_md (valideras i
  POST /api/services). Portkolumnen tillåter NULL men behåller UNIQUE
  (SQLite tillåter flera NULL i UNIQUE-kolumn). API:ts url-fält pekar för
  portlösa poster på /docs/{name} på portalen själv. Posten uppgraderas
  senare med PATCH (eller `svc update NAMN --port N --pid P`) när tjänsten
  startas. I liggaren skrivs portlösa poster med "-" i portkolumnen;
  import_ledger hoppar över sådana rader (regexen kräver siffror).
  Migreringen till nullable port sker i `_migrate_port_nullable()` i
  database.py (tabell-rebuild, idempotent - SQLite kan inte droppa
  NOT NULL med ALTER TABLE).
- **HTML-dokumentation.** Slutar docs_path på .html/.htm serverar
  GET /docs/{name} filens innehåll rakt av som text/html (fristående sida,
  inte inbäddad i docs-templaten). Övriga docs_path renderas som markdown.
- **Delningar (`svc share`).** Fildelning utan att låsa en port per fil:
  portalen serverar delningar på sin egen port under
  `/share/{uid}/{filnamn}` (kanonisk URL; `/share/{uid}` 302-redirectar
  dit). Egen `shares`-tabell (inte `services`) - delningar har ingen
  port/PID och hamnar därför inte i liggaren. `svc share` läser filen och
  POST:ar den base64-kodad i JSON till `/api/shares` (håller CLI:t
  stdlib-rent utan multipart); portalen genererar `uid`
  (`secrets.token_hex(6)`), sparar filen i `data/shares/{uid}/` och en rad.
  Serveras med `content_disposition_type="inline"` så bilder/PDF/HTML visas
  i webbläsaren. `app/delningar.py` hanterar rader, filer och städning.
  **TTL** (`SHARE_TTL_MINUTES`, default 120; `--ttl 0` = aldrig) städas
  lazily vid `list_shares()`/`get_share()` och vid appstart
  (`clean_expired_shares` i lifespan) - samma lata mönster som
  reservationer. Maxstorlek `SHARE_MAX_BYTES` (default 25 MB).
- **Markdown-delningar renderas som läsvy.** Slutar filnamnet på
  `.md`/`.markdown` renderar `GET /share/{uid}/{fil}` källan server-side
  (vid visning, så uppdaterad källa syns) till en självbärande, stylad
  HTML-sida (`app/share_render.py`): inline CSS med portalens palett,
  mörkt/ljust via prefers-color-scheme, mobil-först, ~52rem, kod/tabeller
  scrollar internt (aldrig sidbreddsscroll). `?raw=1` ger källan som
  text/plain, och en "visa källa"-länk pekar dit. Kodblock med angivet språk
  (```python etc) syntaxfärgas med Pygments/codehilite - CSS-klasser (inte
  inline-style, som nh3 hade strippat), och temats CSS inline:as (`default`
  ljust, `monokai` mörkt, bytbara överst i share_render.py). guess_lang=False:
  bara block med angivet språk färgas. **Säkerhet:** python-markdown släpper
  igenom rå-HTML i källan oavsett md_in_html, så outputen saneras med nh3
  (allowlist av taggar/attribut, class bevaras för codehilite) - en delad
  `.md` kan inte köra skript. Andra filtyper är oförändrade (även HTML-
  delningar serveras rakt av; deras highlighting är uppladdarens ansvar).
  Renderaren är generell (`render_text_page` för framtida `.txt`).
  **Utskrift:** `@media print` i samma inline-CSS ger papperslayout oavsett
  färgschema - verktygsraden döljs, vit bakgrund/svart text, ingen kortram,
  full bredd, rubriker bryts inte från sitt stycke, kod/tabeller radbryts i
  stället för att scrolla. Skärmvyn är orörd.
- **Testlistor (`/test`).** Testpunkter betas av i ett UI i
  stället för punkt för punkt i chatten. Egna tabeller
  (`test_sessions`/`test_items` i `app/testruns.py`, inte `database.py` -
  testlistorna hålls samlade i sin egen modul). Punkterna skickas ALLTID in
  explicit som markdown (`N. ` i radbörjan, grupperat med `## rubrik`);
  portalen letar aldrig upp dem själv ur en taskbeskrivning, eftersom en
  numrerad lista där lika gärna kan vara något annat än testfall. Statusar:
  otestad/ok/fel/hoppad plus fri anteckning. `close_session()` stänger
  sessionen och lägger sammanfattningen som backlog-kommentar via CLI:t med
  aktören `ai:portal` - misslyckas skrivningen stängs sessionen ändå och
  texten returneras, så portalen aldrig blir beroende av backlog. Kortet på
  förstasidan visar matchande sessions framsteg (matchning på
  `backlog_project`, annars projektnamnet).
  **`PATCH /api/test/{slug}`** byter punkter och/eller metadata. Statusar
  följer punktens TEXT, inte dess position - en ny punkt insprängd i listan
  ska inte flytta över alla statusar ett steg, och en omskriven punkt ska
  testas om. Rubriken ingår inte i nyckeln (byta namn på en `##` nollställer
  inte punkterna under den), och samma text flera gånger får sina gamla
  statusar i tur och ordning. Positionerna skrivs om till 1..N, eftersom
  `/api/test/{slug}/items/{position}` adresserar punkter per position.
  Modellen skiljer utelämnat fält från `null` (`model_fields_set`) - annars
  skulle en titeländring nolla task_ref och sammanfattningen hamna ingenstans.
  Uppdateringen återöppnar alltid sessionen (`closed_at = NULL`).

- **`PORTAL_BASE_URL`.** Bas-URL för länkar portalen serverar själv (docs,
  delningar). Utelämnar porten när `PORTAL_PORT == 80` så `http://ubuntu-ai`
  räcker. Beräknas vid import i config.py.
- **Tema-buildern (`/tema`).** Klientside-verktyg som GENERERAR en
  tokens.css-snutt (komplement till theme-preview-skillen som visar ett
  befintligt tema). Väljer accent + statusfärger (ok/warn/danger/marker),
  ett harmonischema för att utforska accenten, och exporterar `--<prefix>-*`
  (default `svk`) + hela remappade `--pico-primary-background`-familjen så
  Pico-knappar faktiskt får accenten (inkl. `--pico-primary-inverse` via ett
  härlett `--<prefix>-accent-ink` så knapptexten blir läsbar även på ljus
  accent). All färgmatematik ligger i color.js (enda sanningskällan - ingen
  Python-motsvarighet); builder.js ritar live-preview i ljust+mörkt,
  WCAG-avläsning och bygger CSS-texten.
  **Harmoni räknas i OKLCH på en RYB-nyansaxel** (Adobe Color-metodik):
  rotationen sker på Ittens artistiska hjul (så rödas komplement blir grönt,
  inte cyan) men färgerna byggs i OKLCH med basens L och C konstanta, så hela
  paletten blir perceptuellt jämn i ljushet/mättnad. Ur-gamut-nyanser
  gamut-mappas genom att sänka C (binärsök) med nyans+ljushet bevarade -
  aldrig per-kanal-klamp (som förvrider nyansen). **Interaktivt hjul** via
  self-hostad iro.js: den aktiva (större) punkten är accenten, övriga
  markörer följer schemat. Drag flödar bas -> markörer -> export i lockstep;
  vid drag rörs bara icke-aktiva punkter (ingen kamp mot pekaren).
  **Mörkvarianter härleds** ur ljusfärgen (behåll nyans, dämpa mättnad,
  lyft ljushet) - reverse-engineerat ur befintliga tokens.css-par. **3-vägs
  som default** (även `data-theme`, funkar med manuell temaväxel - superset
  som är ofarligt även för projekt utan växel); kryssruta av ger 2-vägs
  (enbart prefers-color-scheme). **State ligger i
  URL:en** (base/scheme/status/prefix/tw/comp som query) så en design är
  delbar/bokmärkbar och kan återöppnas exakt - samma mekanism används för att
  Claude ska kunna föreslå ett tema via en färdig builder-länk.
  **Följefärger (opt-in, kryssruta av som default).** På = schemats övriga
  nyanser exporteras som extra accenter `--<prefix>-accent-2..N` (full familj:
  hover/focus/ink + mörkvarianter, samma mönster som huvudaccenten), och
  Picos `--pico-secondary`-familj remappas till accent-2. Av håller enkla
  en-accent-teman rena. Genereringen delar `accentFamily()`/`picoRole()` i
  builder.js.
- **Namngivna teman (`/api/themes`).** Persistens + round-trip till Claude:
  buildern har "Spara som..." som POST:ar `{name, spec, tokens_css}` till
  `/api/themes` (klienten skickar den FÄRDIGGENERERADE CSS:en - ingen
  färgmatte i Python, JS är enda sanningskällan). Egen `themes`-tabell (bara
  rad, ingen fil, ingen TTL); `name` är en slug (UNIQUE), upsert via
  `ON CONFLICT(name)`. `GET /api/themes/{name}/tokens.css` serverar den
  lagrade CSS:en som **rå text/css** (inte text/html - no-auth, får inte bli
  XSS) - det är den URL:en Claude WebFetch:ar för att hämta ett tema Rasmus
  designat. `spec` (JSON) lagras bara för att kunna ladda om temat i buildern
  för redigering; `tokens_css` är den auktoritativa artefakten. Buildern
  listar/laddar/raderar teman via samma API.
- **Länkar alltid till http://ubuntu-ai:PORT** (config.SERVICE_HOST),
  aldrig localhost - användaren når VM:en via hostnamn/Tailscale.
- Portalen registrerar sig själv vid start (name "portal", pid
  os.getpid(), docs_path pekar på README.md).

## Vanliga förändringar

- Ny kolumn i services: lägg till i `_SCHEMA` OCH som
  `_ensure_column`-anrop i `init_db()` (guard-mönstret är migreringen).
  Uppdatera även `allowed` i `update_service`, Pydantic-modellerna i
  api.py och ev. CLI-flaggor.
- Ändring av kolumnconstraints (NOT NULL o.l.): kan inte göras med
  ALTER TABLE i SQLite - följ rebuild-mönstret i `_migrate_port_nullable()`
  (rename, ny tabell från `_SCHEMA`, kopiera gemensamma kolumner, droppa
  gamla) och gör kontrollen idempotent via `PRAGMA table_info`.
- Nytt API-endpoint: `app/routes/api.py`, prefix /api.
- Ändring i liggarformatet: `_HEADER` och `write_ledger()` i
  `app/ledger.py`; tänk på att `import_ledger()` måste kunna parsa
  formatet (regexen `_ROW_RE`).

## Verifiering

```bash
cd /home/rasmus/workspace/portal
uv run python -c "from app.main import app; print('OK')"
```

Live-test: starta med `.venv/bin/uvicorn app.main:app --host 0.0.0.0
--port 8890` (logga till dev.log), curl:a /api/health, stoppa exakt den
PID du startade. Kom ihåg att appstart skriver om liggarfilen.
