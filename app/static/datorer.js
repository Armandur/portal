// Datorkorten på /datorkraft: brytaren, måtten, tjänsterna, anspråket och
// formuläret för en ny modellserver. Ritas av datorkraft.js.

const DK_DATORER = document.getElementById("dk-datorer");

let dkDatorer = null; // null tills listan är hämtad
let dkSond = {};      // tjänstens namn -> senaste svaret från sonderingen
let dkLage = {};      // datorns namn -> senaste läget
let dkUpptagen = false;
const dkAndrar = new Set(); // datorer vars brytare just ändras

const dkDator = (namn) => dkDatorer?.find((d) => d.namn === namn);
const dkGb = (mb) => (mb / 1024).toLocaleString("sv-SE", { maximumFractionDigits: 1 });

function dkBesked(text, fel = false) {
  const p = document.getElementById("dk-besked");
  p.textContent = text || "";
  p.className = fel ? "dk-besked fel" : "dk-besked muted";
}

function dkKnapp(text, klass, data, etikett) {
  const knapp = mjEl("button", klass, text);
  knapp.type = "button";
  Object.assign(knapp.dataset, data);
  knapp.disabled = dkUpptagen;
  if (etikett) knapp.setAttribute("aria-label", etikett);
  return knapp;
}

// ---- Brytaren och måtten ----

function dkBrytare(d) {
  if (!d.registrerad) return mjEl("span", "muted", "Inte i datorregistret");
  if (!d.tar_fjarrjobb) return mjEl("span", "muted", "Bara tjänster");
  const ruta = mjEl("input");
  ruta.type = "checkbox";
  ruta.setAttribute("role", "switch");
  ruta.defaultChecked = d.brytare.pa; // Som attribut, så mjSynka ser bytet.
  ruta.disabled = dkAndrar.has(d.namn);
  ruta.dataset.brytare = d.namn;
  ruta.dataset.nyckel = `brytare-${d.namn}`;
  return mjEl("label", "dk-brytare", ruta,
    mjEl("span", "", d.brytare.pa ? "Tar emot jobb" : "Tar inte emot jobb"));
}

function dkMatt(etikett, andel, text) {
  return mjEl("div", "dk-matt", mjEl("span", "", etikett),
    mjStapel(andel, "", etikett), mjEl("span", "dk-varde", text));
}

const dkAndel = (del, hel) => (hel ? Math.min(100, Math.round((100 * del) / hel)) : 0);

// Bara det som går att mäta visas. En dator utan ssh-väg har inget annat än
// det Ollamas eget API ger om sina laddade modeller.
function dkMatten(d) {
  if (!d.har_lage) {
    const mb = dkSond.minne?.[d.namn];
    if (mb === null || mb === undefined || !d.grafikminne_mb) return [];
    return [dkMatt("Ollamas modeller", dkAndel(mb, d.grafikminne_mb),
      `${dkGb(mb)} av ${dkGb(d.grafikminne_mb)} GB grafikminne`)];
  }
  const l = dkLage[d.namn];
  if (!l || l.svarar === null) return [mjEl("p", "ep-meta muted", "Frågar datorn...")];
  const delar = [mjEl("p", "ep-meta",
    mjEl("span", `badge ${l.svarar ? "up" : "down"}`, l.svarar ? "svarar" : "avstängd eller onåbar"))];
  if (l.processor) delar.push(dkMatt("Processor", l.processor.belastning, `${l.processor.belastning} %`));
  if (l.minne) {
    const anvant = l.minne.totalt_mb - l.minne.ledigt_mb;
    delar.push(dkMatt("Minne", dkAndel(anvant, l.minne.totalt_mb),
      `${dkGb(anvant)} av ${dkGb(l.minne.totalt_mb)} GB`));
  }
  if (l.gpu && l.gpu.anvant_mb !== null && l.gpu.fritt_mb !== null) {
    const totalt = l.gpu.anvant_mb + l.gpu.fritt_mb;
    delar.push(dkMatt("Grafikminne", dkAndel(l.gpu.anvant_mb, totalt),
      `${dkGb(l.gpu.anvant_mb)} av ${dkGb(totalt)} GB`));
  }
  if (l.gpu && l.gpu.belastning !== null) {
    delar.push(dkMatt("Grafikkort", l.gpu.belastning, `${l.gpu.belastning} %`));
  }
  if (l.fel) delar.push(mjEl("p", "ep-meta muted", l.fel));
  return delar;
}

// Vad fjärrjobben har lånat just nu, och vem som lånar.
function dkLan(d) {
  const lan = d.lan;
  if (!lan) return null;
  const { tak, lanat, lantagare } = lan;
  const kort = tak.grafikminne_mb
    ? `, ${fjGbText(lanat.grafikminne_mb / 1024)} av ${fjGbText(tak.grafikminne_mb / 1024)} GB grafikminne` : "";
  return mjEl("div", "dk-lan",
    mjEl("p", "ep-meta", `Fjärrjobb lånar ${lanat.karnor} av högst ${fjKarnor(tak.karnor)}, `
      + `${fjGbText(lanat.minne_gb)} av ${fjGbText(tak.minne_gb)} GB minne${kort}. `
      + `${fjKarnor(lan.fria_karnor)} lånas aldrig ut.`),
    lan.hinder && mjEl("p", "ep-meta dk-hinder", `Nya jobb väntar. ${lan.hinder}.`),
    lan.hoppas_over && mjEl("p", "ep-meta dk-hinder", `Hoppas över just nu: ${lan.hoppas_over}.`),
    lantagare.length > 0 && mjEl("ul", "dk-lantagare", lantagare.map((x) => mjEl("li", "ep-meta muted",
      mjEl("strong", "", x.beskrivning), x.projekt ? ` (${x.projekt})` : "",
      x.hela ? ": hela utrymmet, äldre klient" : `: ${fjResurser(x)}`))));
}

// ---- Tjänster och anspråk ----

// Anspråket gäller hela datorn, så det visas en gång per kort. API:t tar ett
// tjänstnamn, och vilken tjänst på datorn som helst ger samma anspråk.
function dkAnsprak(d) {
  if (!d.tjanster.length) return null;
  const a = d.ansprak;
  const namn = d.tjanster[0].name;
  const lage = a
    ? [mjEl("strong", "dk-upptagen", a.agare), " har anspråk ",
      mjEl("span", "muted", `${dkVaraktighet(a.minuter_kvar)} kvar${a.notis ? ` - ${a.notis}` : ""}`)]
    : mjEl("span", "muted", "Inget anspråk, datorn är ledig");
  return mjEl("div", "dk-ansprak", mjEl("span", "", lage), a
    ? dkKnapp("Släpp", "outline secondary", { slapp: namn, vard: d.namn, nyckel: `slapp-${d.namn}` })
    : dkKnapp("Ta anspråk", "outline", { ta: namn, dator: d.namn, nyckel: `ta-${d.namn}` }));
}

// En 20-timmarskörning blir 1200 minuter, och det går inte att läsa.
function dkVaraktighet(minuter) {
  if (minuter < 120) return `${minuter} min`;
  const timmar = Math.floor(minuter / 60);
  const rest = minuter % 60;
  return rest ? `${timmar} h ${rest} min` : `${timmar} h`;
}

// Vad servern har laddat just nu. Tomt betyder att nästa anrop får betala
// modelladdningen.
function dkLaddade(sond) {
  if (!sond.up) return null;
  if (!sond.laddade.length) return mjEl("p", "ep-meta muted", "Ingen modell laddad");
  return sond.laddade.map((m) => {
    const delar = [];
    if (m.gpu_procent !== null) delar.push(`${m.gpu_procent} % GPU`);
    if (m.context) delar.push(`${Math.round(m.context / 1024)}k kontext`);
    if (m.storlek_gb) delar.push(`${mjDecimal(m.storlek_gb)} GB`);
    if (m.minuter_kvar !== null) delar.push(`${m.minuter_kvar} min kvar`);
    const delvis = m.gpu_procent !== null && m.gpu_procent < 50;
    return mjEl("p", "ep-meta", mjEl("strong", "", m.namn), " ",
      mjEl("span", delvis ? "dk-delvis" : "muted", delar.join(" - ")));
  });
}

function dkTjanst(e, antalAvTyp) {
  const sond = dkSond[e.name] || {};
  const status = sond.up === undefined ? null
    : mjEl("span", `badge ${sond.up ? "up" : "down"}`,
      sond.up ? `${sond.models.length} ${sond.models.length === 1 ? "modell" : "modeller"}` : "Svarar inte");
  // Samma regel som servern: den aktiva får tas bort bara när den är ensam
  // i en annan typ än ollama.
  const lasst = e.is_active && (e.typ === "ollama" || antalAvTyp > 1);
  return mjEl("div", "dk-tjanst",
    mjEl("div", "dk-tjanst-huvud", mjEl("strong", "", e.name), mjEl("span", "badge typ", e.typ),
      e.stopgap && mjEl("span", "badge drift", "Tillfällig"), status),
    e.description && mjEl("p", "ep-meta muted", e.description),
    mjEl("p", "ep-meta", mjEl("code", "", e.url), sond.version && mjEl("small", "muted", ` ollama ${sond.version}`)),
    dkLaddade(sond),
    mjEl("div", "dk-knappar",
      e.is_active ? mjEl("span", "badge up", `Används för ${e.typ}`)
        : dkKnapp("Använd den här", "outline", { anvand: e.name, nyckel: `anvand-${e.name}` }, `Använd ${e.name}`),
      !lasst && dkKnapp("Ta bort", "outline secondary", { tabort: e.name, nyckel: `tabort-${e.name}` }, `Ta bort ${e.name}`)));
}

// ---- Korten ----

function dkKort(d, antalPerTyp) {
  return mjId(mjEl("article", `dk-kort ${d.registrerad ? "" : "okand"}`,
    mjEl("div", "dk-huvud", mjEl("h3", "", d.namn), dkBrytare(d)),
    d.maskinvara && mjEl("p", "ep-meta muted",
      `${d.maskinvara}.${d.tar_fjarrjobb ? "" : " Tar inte emot fjärrjobb."}`),
    dkMatten(d),
    dkLan(d),
    mjEl("h4", "", "Tjänster"),
    d.tjanster.length ? d.tjanster.map((e) => dkTjanst(e, antalPerTyp[e.typ]))
      : mjEl("p", "ep-meta muted", "Inga modellservrar registrerade."),
    dkAnsprak(d),
    d.tar_fjarrjobb && mjEl("p", "ep-meta muted",
      "Brytaren gäller fjärrjobb. Tjänsterna fortsätter när den är av.")), d.namn);
}

function dkRitaDatorer() {
  if (!dkDatorer) return;
  const antal = {};
  dkDatorer.forEach((d) => d.tjanster.forEach((e) => { antal[e.typ] = (antal[e.typ] || 0) + 1; }));
  mjSynka(DK_DATORER, dkDatorer.map((d) => dkKort(d, antal)));
}

// ---- Hämtning ----

async function dkHamtaDatorer() {
  try {
    const svar = await apiFetch("/api/datorkraft/datorer");
    // En brytare som ändras just nu behåller sitt visade läge tills svaret kommit.
    dkDatorer = svar.map((d) => (dkAndrar.has(d.namn) ? dkDator(d.namn) || d : d));
    dkRita();
  } catch (err) {
    DK_DATORER.replaceChildren(mjEl("p", "varning", `Datorerna gick inte att hämta: ${err.message}`));
    dkDatorer = null; // Ett gammalt läge på brytaren får inte stå kvar.
  }
}

// Sonderingen kostar en timeout per nedsläckt maskin, så den går mer sällan.
async function dkSondera() {
  try {
    const svar = await apiFetch("/api/datorkraft/datorer?probe=1");
    dkSond = { minne: {} };
    for (const d of svar) {
      dkSond.minne[d.namn] = d.ollama_minne_mb;
      for (const e of d.tjanster) dkSond[e.name] = e;
    }
    dkRita();
  } catch (_) {
    // Snabbhämtningen visar felet.
  }
}

async function dkHamtaLagen() {
  if (document.visibilityState !== "visible" || !dkDatorer) return; // Ingen tittar, så stör inte datorerna.
  await Promise.all(dkDatorer.filter((d) => d.har_lage).map(async (d) => {
    try {
      dkLage[d.namn] = await apiFetch(`/api/datorkraft/datorer/${encodeURIComponent(d.namn)}/lage`);
    } catch (err) {
      dkLage[d.namn] = { svarar: false, fel: `Datorns läge gick inte att hämta: ${err.message}` };
    }
  }));
  dkRita();
}

// ---- Klick ----

async function dkSlaAv(namn) {
  // Listan kan vara fem sekunder gammal, så fråga vad som kör just nu.
  await dkHamtaJobb();
  const kor = mjJobb.pagaende.filter((j) => j.fjarr && j.fjarr.dator === namn && j.fjarr.lage === "kor");
  if (!kor.length) return "klart";
  const flera = kor.length > 1;
  return fjFraga(`Slå av ${namn}?`,
    `${flera ? `${kor.length} jobb körs` : "Ett jobb körs"} just nu: ${kor.map((j) => j.beskrivning).join(", ")}. Väntande jobb ligger kvar i kön.`,
    [["klart", flera ? "Låt jobben bli klara" : "Låt jobbet bli klart", ""], ["avbryt", "Avbryt nu", "fara"],
      ["", "Ångra", "secondary outline"]]);
}

DK_DATORER.addEventListener("change", async (event) => {
  const ruta = event.target.closest("[data-brytare]");
  if (!ruta) return;
  const namn = ruta.dataset.brytare;
  const pa = ruta.checked;
  ruta.checked = !pa; // Visar det sparade läget tills servern bekräftat bytet.
  ruta.disabled = true;
  dkAndrar.add(namn);
  try {
    fjVisaFel("");
    const pagaende = pa ? "klart" : await dkSlaAv(namn);
    if (pagaende) {
      const { andrad } = await apiFetch(`/api/datorkraft/datorer/${encodeURIComponent(namn)}/brytare`,
        { method: "PUT", body: JSON.stringify({ pa, pagaende }) });
      dkDator(namn).brytare = { pa, andrad };
    }
  } catch (err) {
    fjVisaFel(`Brytaren för ${namn} kunde inte ändras: ${err.message}`);
  }
  dkAndrar.delete(namn);
  dkRita();
  document.querySelector(`[data-nyckel="brytare-${CSS.escape(namn)}"]`)?.focus({ preventScroll: true });
  await dkHamtaJobb();
});

const ANSPRAK_DLG = document.getElementById("ansprak-dlg");

// Svarar med det ifyllda namnet, eller null vid Ångra och Esc.
function dkFragaNamn(dator) {
  const falt = document.getElementById("ansprak-namn");
  const fel = document.getElementById("ansprak-fel");
  document.getElementById("ansprak-titel").textContent = `Ta anspråk på ${dator}?`;
  falt.value = "portal-anvandare";
  falt.removeAttribute("aria-invalid");
  fel.hidden = true;
  return new Promise((klart) => {
    ANSPRAK_DLG.returnValue = "";
    ANSPRAK_DLG.addEventListener("close",
      () => klart(ANSPRAK_DLG.returnValue === "ta" ? falt.value.trim() : null), { once: true });
    ANSPRAK_DLG.showModal();
    falt.select();
  });
}

document.getElementById("ansprak-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const falt = document.getElementById("ansprak-namn");
  if (falt.value.trim()) return ANSPRAK_DLG.close("ta");
  falt.setAttribute("aria-invalid", "true");
  document.getElementById("ansprak-fel").hidden = false;
  falt.focus();
});
document.getElementById("ansprak-angra").addEventListener("click", () => ANSPRAK_DLG.close(""));
ANSPRAK_DLG.addEventListener("click", (e) => { if (e.target === ANSPRAK_DLG) ANSPRAK_DLG.close(""); });

// Knappen sitter intill "Använd den här", så ett snett tryck får inte radera.
async function dkFragaOmBorttagning(namn) {
  const e = dkDatorer.flatMap((d) => d.tjanster).find((t) => t.name === namn);
  if (!e) return false;
  const foljd = e.is_active
    ? ` Tjänsten är aktiv. Projekten som använder ${e.typ} får då ingen adress.` : "";
  const val = await fjFraga(`Ta bort ${e.name}?`, `${e.name} på ${e.url} tas bort ur portalen.${foljd}`,
    [["tabort", "Ta bort", "fara"], ["", "Ångra", "secondary outline"]]);
  return val === "tabort";
}

async function dkUtfor(knapp) {
  const { anvand, tabort, ta, slapp } = knapp.dataset;
  const tjanst = (namn) => `/api/datorkraft/tjanster/${encodeURIComponent(namn)}`;
  if (anvand) {
    const svar = await apiFetch("/api/datorkraft/tjanster/aktiv", { method: "POST", body: JSON.stringify({ name: anvand }) });
    dkBesked(`Projekten pratar nu med ${svar.name} för ${svar.typ}.`);
  } else if (ta) {
    const agare = await dkFragaNamn(knapp.dataset.dator);
    if (agare === null) return;
    const svar = await apiFetch(`${tjanst(ta)}/ansprak`, { method: "POST", body: JSON.stringify({ agare, minuter: 60 }) });
    dkBesked(`${svar.ansprak.agare} har värden ${svar.vard} i 60 minuter.`);
  } else if (slapp) {
    await apiFetch(`${tjanst(slapp)}/ansprak`, { method: "DELETE" });
    dkBesked(`Anspråket på värden ${knapp.dataset.vard} släppt.`);
  } else {
    if (!await dkFragaOmBorttagning(tabort)) return;
    await apiFetch(tjanst(tabort), { method: "DELETE" });
    dkBesked(`${tabort} borttagen.`);
  }
}

DK_DATORER.addEventListener("click", async (event) => {
  const knapp = event.target.closest("[data-anvand], [data-tabort], [data-ta], [data-slapp]");
  if (!knapp || dkUpptagen) return;
  dkUpptagen = true;
  dkBesked("");
  try {
    await dkUtfor(knapp);
  } catch (err) {
    dkBesked(err.message, true);
  }
  dkUpptagen = false;
  await dkHamtaDatorer();
  // Omritningen byter ut knappen, så tangentbordets plats sätts tillbaka.
  document.querySelector(`[data-nyckel="${CSS.escape(knapp.dataset.nyckel)}"]`)?.focus({ preventScroll: true });
  await dkSondera();
});

document.getElementById("dk-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  dkBesked("");
  try {
    await apiFetch("/api/datorkraft/tjanster", {
      method: "POST",
      body: JSON.stringify({
        name: form.namn.value,
        url: form.url.value,
        description: form.beskrivning.value,
        typ: form.typ.value,
        vard: form.vard.value || null,
      }),
    });
    form.reset();
    dkBesked("Modellservern är tillagd.");
  } catch (err) {
    dkBesked(err.message, true);
  }
  await dkHamtaDatorer();
  await dkSondera();
});
