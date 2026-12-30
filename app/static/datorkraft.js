// Sidan /datorkraft: hämtar jobben, ritar sammanfattningen, datorerna och
// jobblistan, och startar uppdateringarna. Laddas sist.

let dkFilter = "alla";
let dkJobbHamtade = false;

const dkFiltrera = (jobb) => jobb.filter((j) => dkFilter === "alla" || j.slag === dkFilter);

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

function dkLista(id, rubrik, jobb, tomt, noder) {
  document.getElementById(`${id}-rubrik`).textContent = jobb.length ? `${rubrik} (${jobb.length})` : rubrik;
  document.getElementById(id).replaceChildren(...(jobb.length ? noder : [mjMeta(tomt)]));
}

function dkRitaJobb() {
  if (!dkJobbHamtade) return;
  const pagaende = dkFiltrera(mjJobb.pagaende);
  const kor = pagaende.filter((j) => !fjVantar(j));
  dkLista("dk-kor", "Kör nu", kor, "Inga jobb körs.", kor.map(mjJobbNod));

  // En kö per dator, i den ordning jobben får köra.
  const vantar = pagaende.filter(fjVantar)
    .sort((a, b) => a.fjarr.dator.localeCompare(b.fjarr.dator, "sv") || a.konr - b.konr);
  const noder = [];
  let dator = null;
  for (const j of vantar) {
    if (j.fjarr.dator !== dator) {
      dator = j.fjarr.dator;
      noder.push(mjEl("h4", "dk-ko-dator", `Kön på ${dator}`));
    }
    noder.push(mjJobbNod(j));
  }
  dkLista("dk-vantar", "Väntar", vantar, "Inga jobb väntar.", noder);

  const avslutade = dkFiltrera(mjJobb.avslutade);
  dkLista("dk-avslutade", "Avslutade", avslutade, "Inga avslutade jobb ännu.", avslutade.map(mjJobbNod));
}

function dkRita() {
  // En knapp som just trycks ned får inte bytas ut, då går klicket förlorat.
  // Nästa hämtning ritar i stället.
  if (document.querySelector("main button:active, main summary:active, main label:active")) return;
  // Scrolläge, utfällda delar och fokus överlever omritningen, annars hoppar
  // sidan var 5:e sekund medan man läser. En logg som står längst ner följer med.
  const scroll = {};
  document.querySelectorAll("[data-scroll]").forEach((r) => {
    const langstNer = r.scrollTop + r.clientHeight >= r.scrollHeight - 4;
    scroll[r.dataset.scroll] = { x: r.scrollLeft, y: langstNer ? null : r.scrollTop };
  });
  const oppna = new Set([...document.querySelectorAll("details[data-nyckel][open]")].map((d) => d.dataset.nyckel));
  const fokus = document.activeElement?.dataset?.nyckel;

  dkSumma();
  dkRitaDatorer();
  dkRitaJobb();

  document.querySelectorAll("details[data-nyckel]").forEach((d) => { d.open = oppna.has(d.dataset.nyckel); });
  document.querySelectorAll("[data-scroll]").forEach((r) => {
    const forra = scroll[r.dataset.scroll];
    r.scrollLeft = forra?.x || 0;
    r.scrollTop = forra?.y ?? r.scrollHeight;
  });
  if (fokus) document.querySelector(`[data-nyckel="${CSS.escape(fokus)}"]`)?.focus({ preventScroll: true });
}

async function dkHamtaJobb() {
  const fel = document.getElementById("mj-fel");
  try {
    mjJobb = await apiFetch("/api/datorkraft/jobb");
    dkJobbHamtade = true;
    fel.hidden = true;
    dkRita();
  } catch (err) {
    fel.textContent = `Kunde inte hämta jobben: ${err.message}`;
    fel.hidden = false;
  }
}

document.getElementById("dk-filter").addEventListener("click", (event) => {
  const knapp = event.target.closest("[data-filter]");
  if (!knapp) return;
  dkFilter = knapp.dataset.filter;
  document.querySelectorAll("#dk-filter [data-filter]").forEach((k) => {
    k.setAttribute("aria-pressed", String(k === knapp));
  });
  dkRita(); // Hela omritningen behåller loggarnas scrolläge och det utfällda.
});

dkHamtaDatorer().then(() => { dkHamtaLagen(); dkSondera(); });
dkHamtaJobb();
setInterval(() => { dkHamtaJobb(); dkHamtaDatorer(); }, 5000);
setInterval(dkHamtaLagen, 15000);
setInterval(dkSondera, 30000);
document.addEventListener("visibilitychange", dkHamtaLagen);
