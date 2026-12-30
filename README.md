# Portal

Tjänsteportal för den delade dev-VM:en ubuntu-ai. Flera Claude Code-instanser
bygger och kör dev-servrar parallellt på samma maskin - portalen är
sanningskällan för vilka portar och tjänster som körs.

Portalen:

- visar en webbsida med kort för varje registrerad tjänst (namn, projekt,
  port, beskrivning, länk, live-status) plus en dokumentationsvy per tjänst
  (markdown renderad till HTML, eller en fristående HTML-fil serverad rakt av)
- kan registrera rena dokumentationsposter utan port - t.ex. projektdocs
  som skrivits innan någon tjänst körs - som senare uppgraderas med
  port/PID när tjänsten startas
- auto-genererar den gamla manuella liggaren
  `~/.claude/running-services.md` från databasen efter varje ändring
  (bakåtkompatibilitet: gamla instruktioner läser den filen)
- delar ut garanterat lediga portar (kollar registret, live-lyssnande portar
  via `ss -tlnp` och aktiva reservationer)
- listar alla lyssnande portar, inklusive oregistrerade
- strömmar en tjänsts logg live i webbläsaren (loggfil eller journalen för
  en systemd-unit)
- installerar långlivade projekt som systemd user-tjänster och kan starta
  och stoppa dem från kortvyn
- visar antal öppna todos per projekt (read-only från backlog-verktyget) med
  länk vidare till backlog web
- delar filer på egen URL utan att låsa en port per fil, med automatisk
  städning efter TTL - markdown renderas som läsvy
- hostar testlistor som betas av i ett UI i stället för punkt för punkt i
  chatten, och skriver sammanfattningen tillbaka till backlog-tasken
- genererar teman (accent- och statusfärger som `tokens.css`) i en
  färghjulsbyggare och sparar dem namngivet för hämtning via API

Portalen kör själv på port 8890: http://ubuntu-ai:8890

![Kortvyn med registrerade tjänster](docs/images/kortvyn.png)

Kortvyn: ett kort per tjänst med live-status (uppe, konflikt, nere, docs),
länk, dokumentation, loggknapp och testlistans framsteg. Skärmdumparna i
den här readmen är tagna mot en demoinstans med påhittade tjänster.

## Installation

Kräver Python 3.12 och uv.

```bash
cd ~/workspace/portal
./install.sh
```

Skriptet kör `uv sync`, installerar systemd user unit-filen
(`deploy/portal.service`), startar tjänsten och länkar CLI:t till
`~/.local/bin/svc`. För start vid boot utan aktiv session krävs dessutom:

```bash
sudo loginctl enable-linger rasmus
```

Manuell start utan systemd:

```bash
cd ~/workspace/portal
uv sync
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8890
```

## CLI: svc

CLI:t använder bara stdlib och fungerar utan venv. Bas-URL styrs av
miljövariabeln `PORTAL_URL` (default `http://127.0.0.1:8890`).

```bash
# Lista tjänster med live-status
svc list

# Hämta och reservera en ledig port (skriver bara portnumret - skriptvänligt)
PORT=$(svc port --note "mitt-projekt dev")
PORT=$(svc port --range 8100-8199)

# Registrera en tjänst när den startats
svc register mitt-projekt --port 8123 --project mitt-projekt \
    --pid 12345 --desc "uvicorn app.main (dev)" --by "claude, mitt-projekt" \
    --docs-file /home/rasmus/workspace/mitt-projekt/README.md \
    --log-file /home/rasmus/workspace/mitt-projekt/dev.log

# Uppdatera fält
svc update mitt-projekt --pid 23456 --desc "ny beskrivning"

# Visa detaljer / avregistrera
svc show mitt-projekt
svc unregister mitt-projekt

# Alla lyssnande portar, inklusive oregistrerade
svc ports
```

Gemensamma fält på `register` och `update`: `--pid`, `--desc`, `--docs-file`,
`--docs-md`, `--log-file`, `--kind` (`ephemeral`, `systemd`, `docker`),
`--unit`, `--backlog-project` (när projektet heter något annat i backlog),
`--link ETIKETT=/sökväg` (extra länk på kortet, på tjänstens egen port,
upprepbar och ersätter tidigare länkar) och `--autostart/--no-autostart`.
`update` tar också `--clear-links`.

Portalen tar automatiskt bort efemära poster när porten är ledig och den
registrerade processen har dött.

### Städförslag

På [Städförslag](/stadning) visar portalen poster som den har sett nere i
minst sju dygn. Om en registrerad systemd-enhet eller container saknas
kan den komma med direkt. Gamla testservrar som fortfarande lyssnar har
en egen grupp.

Du kan välja flera döda poster och ta bort dem tillsammans. Portalen
kontrollerar driftläget igen före åtgärden och tar bara bort registerposten.
Välj **Behåll** för att dölja ett förslag och **Ångra behåll** för att visa
det igen.

### Dokumentationsposter (registrering utan port)

Ett projekts dokumentation kan registreras på portalen innan någon tjänst
körs. Utelämna `--port` - då krävs i stället dokumentation via `--docs-file`
eller `--docs-md`:

```bash
# Registrera en docs-post (visas med status "docs" i list och kortvyn)
svc register mitt-projekt-docs --project mitt-projekt \
    --docs-file /home/rasmus/workspace/mitt-projekt/api-utforskning.html \
    --desc "API-utforskning inför bygget"

# Pekar docs-filen på .html/.htm serveras den rakt av som fristående
# HTML-sida på /docs/{namn}; .md renderas som markdown i docs-vyn.

# Uppgradera posten med port och PID när tjänsten väl startats
svc update mitt-projekt-docs --port 8123 --pid 12345
```

Portlösa poster får status `docs`, länkar till sin dokumentationssida i
stället för en port-URL och skrivs med `-` i liggarens portkolumn.

### Permanenta tjänster (systemd)

`svc install` gör ett projekt långlivat: kommandot skriver en systemd
user-unit lokalt på VM:en och registrerar bara unit-namnet i portalen
(startkommandot lämnar aldrig maskinen). Sådana poster får typen `systemd`
och kan startas och stoppas från kortvyn - portalen styr bara units den
själv installerat.

```bash
svc install mitt-projekt \
    --cmd "/home/rasmus/workspace/mitt-projekt/.venv/bin/uvicorn app.main:app --port 8123" \
    --cwd /home/rasmus/workspace/mitt-projekt \
    --port 8123 --autostart
```

### Loggströmning

Har en post en känd loggkälla får dess kort en **Logg**-knapp som strömmar
loggen live i webbläsaren. Källan är antingen `--log-file` (valfri tjänst)
eller journalen för en systemd-unit registrerad med `--kind systemd
--unit NAMN.service`.

```bash
# Efemär dev-server: peka ut loggfilen
svc update mitt-projekt --log-file /home/rasmus/workspace/mitt-projekt/dev.log

# Systemd-tjänst: journalen används automatiskt
svc register min-tjanst --port 8123 --project x --kind systemd \
    --unit min-tjanst.service
```

### Fildelning

`svc share` laddar upp en fil till portalen och ger en länk under
`/share/{uid}/{filnamn}`. Portalen tar bort delningen efter 120 minuter som
standard. Ange `--ttl` för en annan livslängd eller `--ttl 0` för en
delning utan slutdatum. Portalen visar Markdown som en läsvy.
Lägg till `?raw=1` på länken för att se källan.

På [Delningar](/delningar) kan du söka, förlänga och radera delningar.
Sidan visar de 25 senaste per projekt. Sökningen går igenom alla delningar.
Välj **Behåll** för att ta bort en delnings slutdatum.

`svc share` hämtar projektnamnet från git-repot där filen ligger.
Filer i länkade worktrees får huvudrepots namn. Med `--project` kan du
ange ett annat namn. Portalen ersätter den senaste giltiga delningen
om projektet och filens absoluta sökväg matchar. Länken är densamma och filen hamnar överst i projektgruppen.
Utan `--ttl` behåller portalen ett senare slutdatum eller förlänger med standardtiden.
En delning utan slutdatum behåller det läget tills du anger `--ttl`.
Ange `--new-link` om du vill ha en separat länk.

![Delad markdown renderad som läsvy](docs/images/delning.png)

```bash
svc share rapport.md --desc "Granskning av X" --ttl 1440
svc share rapport.md --project mittprojekt --new-link
svc shares
svc unshare a1b2c3d4e5f6
```

Klickprovet skapar och raderar egna provdelningar. Kör det med Playwright
mot en separat testserver och dess databaskopia.

```bash
python tests/e2e_delningar.py --url http://ubuntu-ai:8061 --database data/test-5097/portal.db
```

### Testlistor

`svc test-session` lägger testpunkterna i portalen i stället för i chatten:
en numrerad markdown-lista blir en sida där varje punkt markeras ok, fel,
hoppad eller lämnas otestad, med plats för en anteckning. `close` skriver
sammanfattningen som kommentar på backlog-tasken. Alla listor med framsteg
finns på http://ubuntu-ai:8890/test.

![Testlista där punkterna markeras ok eller fel](docs/images/testlista.png)

```bash
svc test-session create mitt-projekt-780 --title "Testa exportvyn" \
    --items-file testpunkter.md --task TASK-780 --project mitt-projekt
svc test-session list
svc test-session show mitt-projekt-780 --only fel
svc test-session update mitt-projekt-780 --items-file testpunkter.md
svc test-session close mitt-projekt-780
```

Punkterna parsas ur markdown: varje testfall börjar med `N. ` i början av en
rad, och grupperas med `## rubrik`.

`update` byter ut punkterna mot innehållet i filen och kan även ändra titel,
task och projekt (`--title`, `--task`, `--project` - flaggor du utelämnar rörs
inte). Statusar följer med punktens text, inte dess nummer: skjuter du in en ny
punkt först behåller de gamla sin status, och en punkt som skrivits om blir
otestad igen. En stängd session återöppnas av en uppdatering.

### Beslut

`svc beslut` lägger fram beslut för Rasmus som en sida i portalen, ett kort
per beslut. Ett kort är antingen ja eller nej på ett förslag, eller ett val
mellan alternativ där exakt ett är rekommenderat. Vet inte än finns på alla
kort, och varje svar kan få en kommentar. Vyn har också en kommentar till
helheten. Agenten svarar under korten och under helhetskommentaren. Alla vyer
finns på http://ubuntu-ai:8890/beslut.

```bash
svc beslut create portal-3650 --file portal-3650.beslut.json \
    --task TASK-3650 --project portal
svc beslut svar portal-3650
svc beslut svara portal-3650 2 "Svaret under kort 2."
svc beslut svara-hela portal-3650 "Svaret under helhetskommentaren."
svc beslut update portal-3650 --file portal-3650.beslut.json
svc beslut vanta portal-3650 --namn "Claude (portal)"   # i bakgrunden
svc beslut close portal-3650
```

Knappen **Skicka till agenten** längst ner på sidan väcker agenten.
Agenten kör `svc beslut vanta` i bakgrunden. Kommandot hör av sig till
portalen var tredje sekund och avslutas med svaren när Rasmus trycker. Claude
Code väcker sessionen när ett bakgrundskommando avslutas. Sidan visar om någon
lyssnar. Har ingen hört av sig på 20 sekunder står det att Rasmus ska säga
till i chatten. Kommandot tål att portalen startas om och ger upp efter
`--timeout` minuter (standard 480).

Definitionen har samma form som beslutsvy-skillens `.beslut.json`:
`titel`, `underrubrik`, `underlag` (`{text, url}`), `ingress`, `agentnamn`
och listan `beslut`. Ett ja/nej-kort har `id`, `titel`, `forslag` och
`foljd`. Ett flervalskort har i stället `alternativ`, en lista med `id`,
`text`, `foljd` och `rekommenderat`:

```json
{"id": "2", "titel": "2. Vilken stil?", "forslag": "Bakgrunden till valet.",
 "alternativ": [
   {"id": "portal", "text": "Portalens stil", "rekommenderat": true},
   {"id": "egen", "text": "Dagens egna stil", "foljd": "Går snabbare."}]}
```

Sätt `bild` på ett alternativ eller på själva ja/nej-kortet. Ange en lokal
sökväg, absolut eller relativ till `.beslut.json`. `svc beslut create` och
`update` kopierar bilden till vyn. Bilderna får vara högst 5 MiB styck och
20 MiB sammanlagt. Portalen stöder PNG, JPG, WebP och SVG.
En rasterbild får ha högst 16 miljoner pixlar per bildruta och 64 miljoner
pixlar i alla bildrutor tillsammans.

Vid uppdatering kan du också återanvända en befintlig bildlänk från samma vy.

Sätt `bildtext` för att beskriva bilden för skärmläsare. Om fältet saknas
använder sidan förslagets eller alternativets text. Klicka på tumnageln för
att se bilden i större format.

Svaren följer kortets `id`, inte texten. Det är tvärtom mot testlistorna.
Skriver agenten om ett kort med `update` står svaret kvar, och sidan visar
"Kortet ändrat efter ditt svar" tills Rasmus svarar igen. `update` skriver ut
vilka kort det gäller. En stängd vy tar inte emot svar från sidan, men
agenten kan fortfarande svara. En uppdatering öppnar vyn igen.

`close` skriver alla kort, val och kommentarer som kommentar på tasken. Det
ersätter inte agentens eget arbete: besluten ska fortfarande in i backlog
memory och tasks.

### Tema-buildern

http://ubuntu-ai:8890/tema genererar en `tokens.css`-snutt till Pico-baserade
projekt: välj accent- och statusfärger på ett färghjul, utforska
harmonischeman, se live-preview i ljust och mörkt läge med WCAG-avläsning,
och exportera CSS:en. Mörkvarianter härleds automatiskt ur ljusfärgerna.
![Tema-buildern med färghjul, preview och genererad CSS](docs/images/tema-builder.png)

Teman kan sparas namngivet och hämtas rått via
`GET /api/themes/{namn}/tokens.css`, så ett tema kan designas i webbläsaren
och hämtas in i ett projekt utan att kopieras för hand.

### Ollama-växlaren

http://ubuntu-ai:8890/datorkraft bestämmer vilken LLM-server projekten pratar
med. Projekten läser adressen i stället för att hårdkoda den:

```python
BAS = requests.get("http://ubuntu-ai:8890/api/ollama/active").json()["url"]
```

`GET /api/ollama/active` är en ren databasuppslagning och rör aldrig
nätverket - varje LLM-anrop passerar den, så den får inte betala för en
hälsokoll. Sidan frågar i stället `?probe=1` och visar vilka endpoints som
svarar och hur många modeller de har.

Sidan visar också vilken modell servern har laddad just nu, hur stor andel
av den som ligger i VRAM, kontextlängden och hur länge keep-alive håller den
kvar. Ligger mindre än halva modellen på GPU:n märks det i färgen. Står det
"Ingen modell laddad" får nästa anrop betala modelladdningen.

Växlingen är manuell. Portalen byter inte endpoint av sig själv när den
aktiva maskinen är nedsläckt.

#### Tjänsttyper

Varje endpoint har en tjänsttyp, `ollama` eller `whisper`. Varje typ har sin
egen aktiva rad, och en växling sker inom typen. `GET /api/ollama/active`
svarar bara med ollama, så en whisper-server bryter aldrig ollama-klienterna.
Andra typer läses med samma svarsform:

```python
BAS = requests.get("http://ubuntu-ai:8890/api/ollama/active/whisper").json()["url"]
```

En ny endpoint blir ollama om `typ` saknas. Den första endpointen av en typ
blir aktiv direkt. En registrerad endpoint kan inte byta typ. Den aktiva
endpointen i en typ går inte att ta bort, utom när den är ensam i en annan
typ än ollama. Då svarar `/active/{typ}` 503 efteråt. Sidan sonderar bara
ollama-raderna, eftersom sonden frågar efter ollamas egna vägar.

#### Anspråk på en maskin

En lång körning som inte vill bli avbruten tar ett anspråk, ungefär som
filanspråken i `arbetar`:

```sh
curl -X POST .../api/ollama/endpoints/rasmus-dator3/claim \
  -H 'Content-Type: application/json' \
  -d '{"agare": "seriedatabas", "minuter": 1320, "notis": "8000 sidor"}'
```

Anspråket är rådgivande. Det spärrar ingenting - det talar om att någon kör,
så nästa session vet att en omladdning där stör något pågående. Det upphör av
sig självt vid utgångstiden, så ett glömt anspråk låser inte maskinen.

Läsvägen rör aldrig nätverket, så en session kan fråga före varje batch.
Ett eget anspråk går att förlänga genom att ta det igen med samma ägare.

Anspråket gäller värden, inte endpointen. Ollama och whisper på samma maskin
delar grafikminnet, så de ska dela anspråk. Varje endpoint pekar på en värd
(`vard`), som är endpointens namn om inget annat anges. Registrera en andra
tjänst på samma maskin med den första endpointens värd:

```sh
curl -X POST .../api/ollama/endpoints -H 'Content-Type: application/json' \
  -d '{"name": "dator3-whisper", "url": "http://...:9000", "typ": "whisper", "vard": "rasmus-dator3"}'
```

Därefter ger ett anspråk via `dator3-whisper` 409 för en annan ägare via
`rasmus-dator3`, och tvärtom. Modelljobbens automatiska anspråk följer med,
eftersom de går via endpointnamnet. Anspråks-API:t är oförändrat och svarar
också med `vard`.

## API-översikt

Interaktiv API-dokumentation: http://ubuntu-ai:8890/api/docs

| Metod | Sökväg | Beskrivning |
|-------|--------|-------------|
| GET | /api/health | Hälsokoll |
| GET | /api/services | Alla tjänster med live-status |
| GET | /api/services/{name} | En tjänst |
| POST | /api/services | Registrera tjänst |
| PATCH | /api/services/{name} | Uppdatera fält |
| DELETE | /api/services/{name} | Avregistrera |
| GET | /api/services/{name}/logs | Loggström (SSE) |
| POST | /api/services/{name}/start | Starta portalinstallerad systemd-tjänst |
| POST | /api/services/{name}/stop | Stoppa portalinstallerad systemd-tjänst |
| GET | /api/ports | Lyssnande portar + registrerade tjänster |
| POST | /api/ports/reserve | Reservera ledig port, svarar {"port": N} |
| GET | /api/ollama/active | Aktiv ollama-endpoint: {name, url}. Ingen nätverkstrafik |
| GET | /api/ollama/active/{typ} | Aktiv endpoint för en tjänsttyp (`ollama`, `whisper`). 404 vid okänd typ, 503 om ingen är aktiv |
| GET | /api/ollama/endpoints | Alla endpoints. `?probe=1` ger liveness, modellista, vad som är laddat (GPU-andel, kontext, tid kvar) och ollama-version |
| POST | /api/ollama/endpoints | Lägg till eller uppdatera endpoint (`typ`: ollama eller whisper, `vard`: värden anspråken delas på, `stopgap: true` märker den som tillfällig) |
| GET | /api/ollama/endpoints/{name}/claim | Är någon igång på endpointens värd? Ren DB-läsning |
| POST | /api/ollama/endpoints/{name}/claim | Ta rådgivande anspråk på endpointens värd (`agare`, `minuter`, `notis`). 409 om någon annan hunnit före, även via en annan endpoint på samma värd |
| DELETE | /api/ollama/endpoints/{name}/claim | Släpp värdens anspråk. `?agare=` släpper bara det egna |
| POST | /api/ollama/active | Växla aktiv endpoint inom dess typ |
| DELETE | /api/ollama/endpoints/{name} | Ta bort endpoint (inte den aktiva i sin typ, utom en ensam rad av annan typ än ollama) |
| GET | /api/stadning | Städförslag och behållna poster |
| POST | /api/stadning | Ta bort, behåll eller ångra för valda poster |
| GET | /api/todos | Öppna todos per backlog-projekt |
| GET | /api/shares | Aktiva delningar |
| POST | /api/shares | Skapa eller ersätt en delning (fil base64-kodad i JSON) |
| PATCH | /api/shares/{uid} | Lägg till `extra_days` dagar eller ange `null` för att ta bort slutdatum |
| POST | /api/shares/delete | Radera delningar enligt listan `uids` |
| DELETE | /api/shares/{uid} | Ta bort delning (rad + fil) |
| GET | /api/themes | Sparade teman |
| POST | /api/themes | Spara/uppdatera tema (upsert på namn) |
| GET | /api/themes/{name} | Ett tema med spec |
| GET | /api/themes/{name}/tokens.css | Temats CSS som rå text/css |
| DELETE | /api/themes/{name} | Ta bort tema |
| GET | /api/test-sessions | Alla testlistor med framsteg |
| POST | /api/test-sessions | Skapa testlista ur markdown |
| GET | /api/test/{slug} | En testlista |
| PATCH | /api/test/{slug} | Byt punkter eller metadata, återöppnar |
| POST | /api/test/{slug}/items/{position} | Sätt status/anteckning på en punkt |
| POST | /api/test/{slug}/close | Stäng och kommentera backlog-tasken |
| DELETE | /api/test/{slug} | Ta bort testlista |
| GET | /api/beslut | Alla beslutsvyer |
| POST | /api/beslut | Skapa beslutsvy ur en definition |
| GET | /api/beslut/{slug} | En beslutsvy med svar |
| GET | /api/beslut/{slug}/bilder/{bild_id} | Hämta en bild som hör till vyn |
| PATCH | /api/beslut/{slug} | Byt definition eller metadata, återöppnar |
| POST | /api/beslut/{slug}/svar | Rasmus svar på ett kort |
| POST | /api/beslut/{slug}/kommentar | Rasmus kommentar till hela vyn |
| POST | /api/beslut/{slug}/agent | Agentens svar under ett kort eller hela vyn |
| POST | /api/beslut/{slug}/skicka | Knappen Skicka till agenten |
| POST | /api/beslut/{slug}/lyssnar | En väntande agent hör av sig |
| POST | /api/beslut/{slug}/close | Stäng och kommentera backlog-tasken |
| DELETE | /api/beslut/{slug} | Ta bort beslutsvy |

Statusvärden per tjänst:

| Status | Betydelse |
|--------|-----------|
| `up` | Porten lyssnar (PID okänd eller matchar), eller systemd-uniten är aktiv |
| `conflict` | Porten lyssnar men med annan PID än den registrerade |
| `down` | Inget lyssnar, och uniten är inte aktiv |
| `drift` | Systemd-unit och verklighet går isär: uniten är aktiv men porten lyssnar inte, eller uniten är inaktiv medan porten lyssnar |
| `starting` / `stopping` | Uniten håller på att starta respektive stoppa |
| `docs` | Dokumentationspost utan port |
| `unknown` | Systemd-statusen kunde inte läsas |

Portreservationer gäller 15 minuter och städas därefter bort automatiskt.
När en tjänst registreras på en reserverad port förbrukas reservationen.

## Liggaren

`~/.claude/running-services.md` skrivs om av portalen efter varje
create/update/delete. Redigera den inte för hand - använd `svc` eller API:t.
Vid appstart importeras tabellrader vars port inte redan finns i databasen
(så manuellt tillagda tjänster från gamla flödet inte tappas); databasen
vinner vid konflikt.

## Konfiguration

Allt är överridbart via miljövariabler, se `.env.example` för hela listan -
bland annat databas- och liggarsökväg (`PORTAL_DB_PATH`,
`PORTAL_LEDGER_PATH`), portalens egen host och port, hostnamnet som används
i länkar (`PORTAL_SERVICE_HOST`, default `ubuntu-ai` - aldrig localhost),
TTL och maxstorlek för delningar samt sökvägen till backlog-CLI:t.

## Docker (reservspår - systemd är primär driftväg)

Containern behöver host-nätverk och host-PID-namespace för att `ss -tlnp`
ska se värdens portar och processer, samt volymer för databasen och liggaren:

```bash
docker build -t portal .
docker run -d --name portal \
    --network host --pid host \
    -v ~/workspace/portal/data:/app/data \
    -v ~/.claude/running-services.md:/root/.claude/running-services.md \
    -e PORTAL_LEDGER_PATH=/root/.claude/running-services.md \
    portal
```
