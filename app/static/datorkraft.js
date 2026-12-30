// Sidan /datorkraft: hämtar jobben, ritar sammanfattningen, datorerna och
// jobblistan, och startar uppdateringarna. Laddas sist.

let dkFilter = "alla";
let dkJobbHamtade = false;

// De avslutade jobben sidan visar. Den regelbundna hämtningen bär bara de
// senaste, och de äldre ligger kvar här när man har tryckt Visa fler.
let dkAvslutade = [];
let dkTotalt = 0;
let dkFler = false;
let dkUtokad = false;
// Jobbet som adressen pekar ut med #uuid, oavsett ålder och filter.
let dkLank = null;

const dkFiltrera = (jobb) => jobb.filter((j) => dkFilter === "alla" || j.slag === dkFilter);

const dkHittaJobb = (uuid) => [...mjJobb.pagaende, ...dkAvslutade, ...(dkLank?.jobb ? [dkLank.jobb] : [])]
  .find((j) => j.uuid === uuid);

function dkSumma() {
  if (!dkJobbHamtade || !dkDatorer) return;
  const vantar = mjJobb.pagaende.filter(fjVantar).length;
  const kor = mjJobb.pagaende.length - vantar;
  const registrerade = dkDatorer.filter((d) => d.registrerad);
  const tar = registrerade.filter((d) => d.brytare?.pa).length;
  document.getElementById("dk-summa").replaceChildren(
    mjEl("strong", "", `${kor} jobb kör och ${vantar} väntar.`),
    ` ${tar} av ${registrerade.length} datorer tar emot fjärrjobb.`);
}

function dkLista(id, rubrik, jobb, tomt, noder, antal = jobb.length) {
  document.getElementById(`${id}-rubrik`).textContent = antal ? `${rubrik} (${antal})` : rubrik;
  mjSynka(document.getElementById(id), jobb.length ? noder : [mjId(mjMeta(tomt), "tomt")]);
}

function dkRitaJobb() {
  if (!dkJobbHamtade) return;
  const pagaende = dkFiltrera(mjJobb.pagaende);
  const kor = pagaende.filter((j) => !fjVantar(j));
  dkLista("dk-kor", "Kör nu", kor, "Inga jobb körs.", kor.map(mjJobbNod));

  // En kö per dator, i den ordning jobben får köra. Jobb som kan köra på flera
  // datorer står för sig.
  const vantar = pagaende.filter(fjVantar)
    .sort((a, b) => fjDatorer(a).localeCompare(fjDatorer(b), "sv") || a.konr - b.konr);
  const noder = [];
  let dator = null;
  for (const j of vantar) {
    if (fjDatorer(j) !== dator) {
      dator = fjDatorer(j);
      noder.push(mjId(mjEl("h4", "dk-ko-dator", `Kön på ${dator}`), `ko-${dator}`));
    }
    noder.push(mjJobbNod(j));
  }
  dkLista("dk-vantar", "Väntar", vantar, "Inga jobb väntar.", noder);

  dkLista("dk-avslutade", "Avslutade", dkAvslutade, "Inga avslutade jobb ännu.",
    dkAvslutade.map(mjJobbNod), dkTotalt);
  document.getElementById("dk-fler").hidden = !dkFler;
  dkRitaLank(pagaende);
}

// Ett länkat jobb som redan står under Kör nu eller Väntar får ingen egen ruta.
function dkRitaLank(synliga) {
  const ruta = document.getElementById("dk-lank");
  const iListan = dkLank && synliga.some((j) => j.uuid === dkLank.uuid);
  ruta.hidden = !dkLank || iListan || dkLank.jobb === undefined;
  if (!ruta.hidden) {
    mjSynka(document.getElementById("dk-lank-jobb"), [dkLank.jobb ? mjJobbNod(dkLank.jobb)
      : mjId(mjMeta("Jobbet finns inte längre."), "saknas")]);
  }
  if (!dkLank || dkLank.visad || (!iListan && ruta.hidden)) return;
  dkLank.visad = true;
  const mal = iListan ? document.querySelector(`[data-id="${CSS.escape(dkLank.uuid)}"]`) : ruta;
  mal.scrollIntoView({ block: "start" });
}

function dkRita() {
  // En knapp som just trycks ned får inte bytas ut, då går klicket förlorat.
  // Nästa hämtning ritar i stället.
  if (document.querySelector("main button:active, main summary:active, main label:active")) return;
  const fokus = document.activeElement?.dataset?.nyckel;
  dkSumma();
  dkRitaDatorer();
  dkRitaJobb();
  if (fokus && document.activeElement?.dataset?.nyckel !== fokus) {
    document.querySelector(`[data-nyckel="${CSS.escape(fokus)}"]`)?.focus({ preventScroll: true });
  }
}

// ---- Hämtning ----

function dkVisaJobbfel(err) {
  const fel = document.getElementById("mj-fel");
  fel.hidden = !err;
  fel.textContent = err ? `Kunde inte hämta jobben: ${err.message}` : "";
}

function dkTaEmot(svar) {
  mjJobb = { pagaende: svar.pagaende };
  dkTotalt = svar.avslutade_totalt;
  if (!dkUtokad) {
    dkAvslutade = svar.avslutade;
    dkFler = svar.fler;
    return;
  }
  // Nya avslutade läggs till överst utan att de äldre försvinner.
  const alla = new Map(dkAvslutade.concat(svar.avslutade).map((j) => [j.uuid, j]));
  svar.pagaende.forEach((j) => alla.delete(j.uuid));
  dkAvslutade = [...alla.values()].sort((a, b) => b.senast - a.senast);
}

async function dkHamtaLank() {
  const lank = dkLank;
  if (!lank) return;
  try {
    lank.jobb = await apiFetch(`/api/datorkraft/jobb/${encodeURIComponent(lank.uuid)}`);
  } catch (err) {
    // Bara ett tydligt besked om att jobbet saknas tar bort det ur rutan.
    if (err.message === "Jobbet finns inte.") lank.jobb = null;
  }
}

async function dkHamtaJobb() {
  const filtret = dkFilter;
  try {
    const [svar] = await Promise.all(
      [apiFetch(`/api/datorkraft/jobb?filter=${filtret}`), dkHamtaLank()]);
    if (filtret !== dkFilter) return; // Ett sent svar för ett annat filter.
    dkTaEmot(svar);
    dkJobbHamtade = true;
    dkVisaJobbfel(null);
    dkRita();
  } catch (err) {
    dkVisaJobbfel(err);
  }
}

async function dkVisaFler(knapp) {
  const aldst = dkAvslutade[dkAvslutade.length - 1];
  const filtret = dkFilter;
  knapp.disabled = true;
  try {
    const svar = await apiFetch(`/api/datorkraft/jobb?filter=${filtret}&antal=20`
      + `&fore_senast=${aldst.senast}&fore_uuid=${encodeURIComponent(aldst.uuid)}`);
    if (filtret === dkFilter) {
      dkUtokad = true;
      dkAvslutade = dkAvslutade.concat(svar.avslutade);
      dkFler = svar.fler;
      dkRitaJobb();
    }
    dkVisaJobbfel(null);
  } catch (err) {
    dkVisaJobbfel(err);
  }
  knapp.disabled = false;
}

function dkLasLank() {
  const uuid = location.hash.slice(1);
  dkLank = /^[A-Za-z0-9-]{8,64}$/.test(uuid) ? { uuid } : null;
}

document.getElementById("dk-fler").addEventListener("click", (e) => dkVisaFler(e.currentTarget));
document.getElementById("dk-lank-stang").addEventListener("click", () => {
  history.replaceState(null, "", location.pathname + location.search);
  dkLank = null;
  dkRitaJobb();
});
window.addEventListener("hashchange", () => { dkLasLank(); dkHamtaJobb(); });

document.getElementById("dk-filter").addEventListener("click", (event) => {
  const knapp = event.target.closest("[data-filter]");
  if (!knapp) return;
  dkFilter = knapp.dataset.filter;
  document.querySelectorAll("#dk-filter [data-filter]").forEach((k) => {
    k.setAttribute("aria-pressed", String(k === knapp));
  });
  // Visa det som redan finns av filtret medan servern svarar.
  dkAvslutade = dkFiltrera(dkAvslutade);
  dkUtokad = false;
  dkFler = false;
  dkRita();
  dkHamtaJobb();
});

dkLasLank();
dkHamtaDatorer().then(() => { dkHamtaLagen(); dkSondera(); });
dkHamtaJobb();
setInterval(() => { dkHamtaJobb(); dkHamtaDatorer(); }, 5000);
setInterval(dkHamtaLagen, 15000);
setInterval(dkSondera, 30000);
document.addEventListener("visibilitychange", dkHamtaLagen);
