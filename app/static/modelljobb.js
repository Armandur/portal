// Modelljobb: pågående körningar grupperade per endpoint, med förlopp,
// beräknad sluttid och previews. Jobben pollas ofta, endpointernas hälsa
// sällan - en sondering kostar en timeout per nedsläckt maskin.
// Fjärrjobben (brytaren, kön, loggen) ligger i fjarrjobb.js.
//
// Texterna kommer från vilken klient som helst. Allt byggs därför som
// DOM-noder med textContent, aldrig med innerHTML.

const MJ_LISTA = document.getElementById("mj-lista");
const MJ_AVSLUTADE = document.getElementById("mj-avslutade");
const MJ_FEL = document.getElementById("mj-fel");
const MJ_DLG = document.getElementById("mj-dlg");

let mjJobb = { pagaende: [], avslutade: [] };
let mjEndpoints = [];

// Barnen är noder eller text. Tomma värden hoppas över.
function mjEl(tagg, klass, ...barn) {
  const e = document.createElement(tagg);
  if (klass) e.className = klass;
  e.append(...barn.flat().filter((b) => b !== null && b !== undefined && b !== "" && b !== false));
  return e;
}

const mjMeta = (text) => mjEl("p", "ep-meta muted", text);

function mjTid(s) {
  if (s === null || s === undefined) return "okänt";
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  return `${(s / 3600).toFixed(1).replace(".", ",")} h`;
}

function mjKlocka(sekunderKvar) {
  return new Date(Date.now() + sekunderKvar * 1000)
    .toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
}

const mjDecimal = (x) => String(x).replace(".", ",");

function mjStapel(procent, klass, etikett) {
  const fyllning = mjEl("i");
  const stapel = mjEl("div", `mj-bar ${klass}`, fyllning);
  stapel.setAttribute("role", "progressbar");
  stapel.setAttribute("aria-label", etikett);
  stapel.setAttribute("aria-valuemin", "0");
  stapel.setAttribute("aria-valuemax", "100");
  // Okänt totalt: stapeln glider i stället, och då får ingen inline-bredd
  // skriva över den.
  if (procent !== null) {
    stapel.setAttribute("aria-valuenow", procent);
    fyllning.style.width = `${procent}%`;
  }
  return stapel;
}

// Ett avslutat spår har ingen sluttid och väntar inte på något svar.
function mjSpar(s, avslutat) {
  const okand = s.totalt === null;
  const takt = s.per_enhet ? `${mjDecimal(s.per_enhet)} s per enhet` : "takt okänd än";
  let info;
  if (s.lage === "klar") info = `klar · ${s.klara} st · ${takt}`;
  else if (s.lage === "väntar") info = "väntar · sluttid okänd tills spåret startat";
  else if (avslutat) info = okand ? `${s.klara} gjorda` : `${s.klara} av ${s.totalt} (${s.procent} %) när det sist hördes av`;
  else if (okand) info = `${s.klara} gjorda · ${takt} · totalt okänt`;
  else {
    const kvar = s.kvar_sekunder !== null
      ? ` · klart ${mjKlocka(s.kvar_sekunder)} (om ${mjTid(s.kvar_sekunder)})` : "";
    info = `${s.klara} av ${s.totalt} (${s.procent} %) · ${takt}${kvar}`;
  }
  // Modellens egna siffror, när klienten skickar dem (VERSION 2).
  const extra = [];
  if (s.tok_per_s) extra.push(`${mjDecimal(s.tok_per_s)} tok/s`);
  if (s.avklippta) extra.push(`${s.avklippta} avklippta`);
  if (extra.length) info += ` · ${extra.join(" · ")}`;
  const vantar = !avslutat && s.vantar_sekunder !== null && s.vantar_sekunder !== undefined
    ? mjEl("span", `spar-info ${s.fastnat ? "mj-fastnat" : ""}`,
      `${s.fastnat ? "Har troligen fastnat: " : ""}väntar på svar sedan ${mjTid(s.vantar_sekunder)}${s.anrop_rubrik ? ` (${s.anrop_rubrik})` : ""}`) : null;
  const klar = s.lage === "klar";
  const procent = klar ? 100 : okand ? null : (s.procent || 0);
  return mjEl("div", "spar", mjEl("span", "spar-namn", s.modell),
    mjStapel(procent, klar ? "klar" : okand && s.lage === "pågår" && !avslutat ? "okand" : "", s.modell),
    mjEl("span", "spar-info", info), vantar);
}

const MJ_AVKLIPPT = ["length", "max_tokens"];

function mjMetaText(meta) {
  if (!meta) return "";
  const delar = [];
  if (meta.tokens) delar.push(`${meta.tokens} token`);
  if (meta.tok_per_s) delar.push(`${mjDecimal(meta.tok_per_s)} tok/s`);
  if (meta.total_s) delar.push(`${mjDecimal(meta.total_s)} s`);
  if (meta.done_reason) delar.push(`stopp: ${meta.done_reason}`);
  return delar.join(" · ");
}

// Svar i json-format visas indraget. Går det inte att tolka visas texten som den är.
function mjFormatera(text, format) {
  if (!text || format !== "json") return text || "";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch (_) {
    return text;
  }
}

function mjBild(url, alt) {
  const img = mjEl("img");
  img.src = url;
  img.alt = alt;
  img.loading = "lazy";
  return img;
}

// Klicket fångas centralt och öppnar jämförelsen för previewen.
function mjPreviewKnapp(j, p, klass, ...barn) {
  const knapp = mjEl("button", klass, ...barn);
  knapp.type = "button";
  knapp.dataset.uuid = j.uuid;
  knapp.dataset.preview = p.id;
  knapp.dataset.nyckel = `preview-${p.id}-${klass}`;
  return knapp;
}

function mjPreview(j, p) {
  // Kortet visar det som säger mest: en bild om någon del har en, och svaret
  // före indata som text.
  const bildUrl = p.indata.bild || p.svar.bild;
  return mjPreviewKnapp(j, p, `prev ${p.jamfor ? "jamforbar" : ""}`,
    bildUrl && mjBild(bildUrl, ""),
    p.jamfor && [mjEl("span", "badge docs", "jämför"), " "],
    p.meta && MJ_AVKLIPPT.includes(p.meta.done_reason) && [mjEl("span", "badge down", "avklippt"), " "],
    mjEl("strong", "", p.rubrik), " · ", mjEl("span", "muted", p.spar),
    mjEl("span", "txt", p.svar.text || p.indata.text));
}

function mjUtfallbar(nyckel, rubrik, ...barn) {
  const d = mjEl("details", "prompt", mjEl("summary", "", rubrik), ...barn);
  d.dataset.nyckel = nyckel;
  return d;
}

// Jobbets prompt och de spår som har en egen. Spår utan egen prompt kör
// jobbets och listas inte separat.
function mjPrompter(j) {
  const lista = [];
  if (j.prompt) lista.push({ rubrik: j.spar.some((s) => s.prompt) ? "Jobbet" : "", text: j.prompt });
  for (const s of j.spar) if (s.prompt) lista.push({ rubrik: s.modell, text: s.prompt });
  return lista;
}

function mjJobbNod(j) {
  const sluttid = j.overgivet
    ? (j.fjarr ? `avslutat, inget hört på ${mjTid(j.sedan)}` : `övergivet, tyst i ${mjTid(j.sedan)}`)
    : j.klar ? `${j.fjarr ? "slut" : "klart"} efter ${mjTid(j.tid)}`
    : fjVantar(j) ? "" : j.kvar_sekunder !== null ? `allt klart ca ${mjKlocka(j.kvar_sekunder)}` : "sluttid okänd";
  const vem = j.fjarr
    ? [j.agare && `ägare ${j.agare}`, fjPlats(j), j.projekt]
    : [j.projekt, j.agare, j.host];
  const varningar = [];
  if (j.tyst) varningar.push(`Inget hört på ${mjTid(j.sedan)}. Gränsen för det här jobbet är ${mjTid(j.tyst_grans)}.`);
  if (fjTappat(j)) varningar.push("Kontakten med jobbet bröts innan det blev klart. Hör det av sig igen visas det som pågående.");
  if (j.ansprak_konflikt) varningar.push(`Anspråket gick inte att ta: ${j.ansprak_konflikt}`);
  const slutbild = fjSlutbild(j);
  const previews = j.previews.filter((p) => p !== slutbild).slice(0, 24);
  const prompter = mjPrompter(j);
  const remsa = previews.length ? mjEl("div", "remsa", previews.map((p) => mjPreview(j, p))) : null;
  if (remsa) remsa.dataset.scroll = `remsa-${j.uuid}`;
  return mjEl("div", "jobb",
    mjEl("div", "jobb-head", mjEl("strong", "", j.beskrivning, j.fjarr && [" ", fjBadge(j)]),
      sluttid && mjEl("span", "muted jobb-sub", sluttid)),
    mjEl("div", "muted jobb-sub",
      [...vem, j.fjarr && j.overgivet ? `hördes av i ${mjTid(j.tid - j.sedan)}`
        : `${j.klar ? "tog" : fjVantar(j) ? "i kön" : "pågått"} ${mjTid(j.tid)}`, `senast hört ${mjTid(j.sedan)} sedan`]
        .filter(Boolean).join(" · ")),
    varningar.map((v) => mjEl("p", "varning", v)),
    fjVantar(j) ? fjOrsak(j) : j.spar.map((s) => mjSpar(s, Boolean(j.fjarr) && j.overgivet)),
    j.fjarr && fjGpu(j),
    prompter.length > 0 && mjUtfallbar(`prompt-${j.uuid}`, "Prompt",
      prompter.map((p) => [p.rubrik && mjEl("h4", "", p.rubrik), mjEl("pre", "", p.text)]).flat()),
    j.fel.slice(-3).map((f) => mjEl("p", "felrad", f.modell ? `${f.modell}: ` : "", f.text)),
    slutbild && mjPreviewKnapp(j, slutbild, "fj-slutbild", mjBild(slutbild.svar.bild, `Slutbild: ${slutbild.rubrik}`)),
    remsa,
    j.fjarr && fjSlut(j));
}

function mjEndpointMeta(ep) {
  if (!ep) return "";
  const delar = [];
  if (ep.description) delar.push(ep.description);
  if (ep.ansprak) delar.push(`anspråk: ${ep.ansprak.agare}, ${ep.ansprak.minuter_kvar} min kvar`);
  if (ep.laddade) {
    delar.push(ep.laddade.length
      ? `laddat: ${ep.laddade.map((m) => `${m.namn}${m.gpu_procent !== null ? ` ${m.gpu_procent} % GPU` : ""}`).join(", ")}`
      : "inget laddat");
  }
  return delar.join(" · ");
}

function mjBadge(ep) {
  if (!ep) return [mjEl("span", "badge docs", "extern")];
  const delar = [];
  if (ep.up !== undefined) delar.push(mjEl("span", `badge ${ep.up ? "up" : "down"}`, ep.up ? "uppe" : "svarar inte"));
  if (ep.is_active) delar.push(mjEl("span", "badge docs", "aktiv i växlaren"));
  return delar;
}

function mjRita() {
  // En knapp som just trycks ned får inte bytas ut, då går klicket förlorat.
  // Nästa hämtning ritar i stället.
  if (document.querySelector("main button:active, main summary:active")) return;
  // Scrolläge, utfällda delar och fokus överlever omritningen, annars hoppar
  // sidan var 5:e sekund medan man läser. En logg som står längst ner följer med.
  const scroll = {};
  document.querySelectorAll("[data-scroll]").forEach((r) => {
    const langstNer = r.scrollTop + r.clientHeight >= r.scrollHeight - 4;
    scroll[r.dataset.scroll] = { x: r.scrollLeft, y: langstNer ? null : r.scrollTop };
  });
  const oppna = new Set([...document.querySelectorAll("details[data-nyckel][open]")].map((d) => d.dataset.nyckel));
  const fokus = document.activeElement?.dataset?.nyckel;

  const ovriga = mjJobb.pagaende.filter((j) => !j.fjarr);
  const grupper = new Map(mjEndpoints.map((e) => [e.name, []]));
  for (const j of ovriga) {
    const nyckel = j.endpointnamn || j.endpoint || "okänd endpoint";
    if (!grupper.has(nyckel)) grupper.set(nyckel, []);
    grupper.get(nyckel).push(j);
  }
  const artiklar = [...grupper.entries()].map(([namn, jobb]) => {
    const ep = mjEndpoints.find((e) => e.name === namn);
    const meta = mjEndpointMeta(ep);
    return mjEl("article", `endpoint ${ep && ep.is_active ? "ollama-active" : ""}`,
      mjEl("div", "ep-head", mjEl("h3", "", namn), mjBadge(ep)),
      meta && mjMeta(meta),
      jobb.length ? jobb.map(mjJobbNod) : mjMeta("Inga pågående jobb."));
  });
  MJ_LISTA.replaceChildren(...(artiklar.length ? artiklar : [mjEl("p", "muted", "Inga endpoints och inga pågående jobb.")]));
  fjRitaJobb(mjJobb.pagaende.filter((j) => j.fjarr));

  document.getElementById("mj-avslutade-rubrik").textContent = `Avslutade jobb (${mjJobb.avslutade.length})`;
  MJ_AVSLUTADE.replaceChildren(...(mjJobb.avslutade.length
    ? mjJobb.avslutade.map(mjJobbNod) : [mjEl("p", "muted", "Inga avslutade jobb ännu.")]));

  document.querySelectorAll("details[data-nyckel]").forEach((d) => { d.open = oppna.has(d.dataset.nyckel); });
  document.querySelectorAll("[data-scroll]").forEach((r) => {
    const forra = scroll[r.dataset.scroll];
    r.scrollLeft = forra?.x || 0;
    r.scrollTop = forra?.y ?? r.scrollHeight;
  });
  if (fokus) document.querySelector(`[data-nyckel="${CSS.escape(fokus)}"]`)?.focus({ preventScroll: true });
}

function mjVisaFel(text) {
  MJ_FEL.hidden = !text;
  MJ_FEL.textContent = text || "";
}

async function mjHamtaJobb() {
  try {
    mjJobb = await apiFetch("/api/modelljobb");
    mjVisaFel("");
    mjRita();
  } catch (err) {
    mjVisaFel(`Kunde inte hämta jobben: ${err.message}`);
  }
}

async function mjHamtaEndpoints(sondera) {
  try {
    mjEndpoints = await apiFetch(`/api/ollama/endpoints${sondera ? "?probe=1" : ""}`);
    mjRita();
  } catch (err) {
    mjVisaFel(`Kunde inte hämta endpoints: ${err.message}`);
  }
}

function mjDel(del_, format, alt) {
  return [del_.bild && mjBild(del_.bild, alt),
    del_.text && mjEl("pre", "", mjFormatera(del_.text, format))].filter(Boolean);
}

function mjOppnaJamforelse(uuid, id) {
  const j = [...mjJobb.pagaende, ...mjJobb.avslutade].find((x) => x.uuid === uuid);
  if (!j) return;
  const vald = j.previews.find((p) => p.id === id);
  if (!vald) return;
  // Samma rubrik från varje spår, sida vid sida. Jämförelsepreviews går före,
  // de är de som garanterat finns kvar för alla modeller.
  const samma = j.previews.filter((p) => p.rubrik === vald.rubrik);
  const spar = [...new Set([...j.spar.map((s) => s.modell), ...samma.map((p) => p.spar)])];
  // Indata är densamma för alla spår, så den visas en gång överst.
  const indata = samma.find((p) => p.indata.bild || p.indata.text);
  const prompt = (rubrik, text) => mjEl("details", "", mjEl("summary", "", rubrik), mjEl("pre", "", text));
  document.getElementById("mj-dlg-titel").textContent = `${vald.rubrik} · ${j.beskrivning}`;
  document.getElementById("mj-dlg-bild").replaceChildren(
    ...(indata ? [mjEl("h4", "mj-del", "Indata"), ...mjDel(indata.indata, "text", `Indata ${vald.rubrik}`)] : []),
    ...(j.prompt ? [prompt("Prompt", j.prompt)] : []));
  document.getElementById("mj-dlg-jamfor").replaceChildren(...spar.map((s) => {
    const svar = samma.filter((p) => p.spar === s).sort((a, b) => b.jamfor - a.jamfor)[0];
    const egen = j.spar.find((x) => x.modell === s && x.prompt);
    const innehall = svar ? mjDel(svar.svar, svar.format, `Svar från ${s}`) : [];
    const meta = svar ? mjMetaText(svar.meta) : "";
    return mjEl("div", "", mjEl("h4", "", s),
      meta && mjEl("p", `ep-meta ${MJ_AVKLIPPT.includes(svar.meta.done_reason) ? "mj-fastnat" : "muted"}`, meta),
      innehall.length ? innehall : mjMeta(svar ? "(tomt svar)" : "Inget sparat svar för den här rubriken."),
      egen && prompt("Spårets prompt", egen.prompt));
  }));
  MJ_DLG.showModal();
}

document.addEventListener("click", (e) => {
  const knapp = e.target.closest("[data-preview]");
  if (knapp) mjOppnaJamforelse(knapp.dataset.uuid, Number(knapp.dataset.preview));
});
document.getElementById("mj-stang").addEventListener("click", () => MJ_DLG.close());
MJ_DLG.addEventListener("click", (e) => { if (e.target === MJ_DLG) MJ_DLG.close(); });

mjHamtaEndpoints(false).then(() => mjHamtaEndpoints(true));
fjHamtaBrytare();
fjHamtaDator();
mjHamtaJobb();
setInterval(() => { mjHamtaJobb(); fjHamtaBrytare(); }, 5000);
setInterval(fjHamtaDator, 15000);
setInterval(() => mjHamtaEndpoints(true), 30000);
