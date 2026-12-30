// Fjärrjobb på /modelljobb: brytaren för rasmus-dator3, datorns läge, kön,
// loggen och avbrott. Laddas före modelljobb.js, som ritar jobben (mjJobbNod)
// och startar hämtningarna. Portalen begär bara avbrott, klienten stoppar själv.

const FJ_DATOR = document.getElementById("fj-dator").dataset.dator;
const FJ_BRYTARE = document.getElementById("fj-brytare");
const FJ_DLG = document.getElementById("fj-dlg");

let fjBrytare = null; // null tills läget är hämtat

const fjSlutat = (j) => j.klar || j.overgivet;
const fjVantar = (j) => Boolean(j.fjarr) && !fjSlutat(j) && j.fjarr.lage === "vantar";
// Tystnade innan klienten hade sagt hur det gick.
const fjTappat = (j) => Boolean(j.fjarr) && j.overgivet && ["vantar", "kor"].includes(j.fjarr.lage);
const fjTal = (n) => Math.round(n).toLocaleString("sv-SE");

function fjVisaFel(text) {
  const p = document.getElementById("fj-fel");
  p.hidden = !text;
  p.textContent = text || "";
}

// ---- Delar av ett jobbkort, anropade från mjJobbNod ----

function fjPlats(j) {
  const verb = fjVantar(j) ? "ska köras" : !fjSlutat(j) ? "körs"
    : j.fjarr.lage === "vantar" ? "hann inte köras" : "kördes";
  return `${verb} på ${j.fjarr.dator}`;
}

const FJ_LAGEN = {
  vantar: ["conflict", "väntar"], kor: ["docs", "kör"], klart: ["up", "klart"],
  fel: ["down", "fel"], avbrutet: ["down", "avbrutet"],
};

function fjBadge(j) {
  if (fjTappat(j)) return mjEl("span", "badge down", "tappad kontakt");
  const [klass, text] = FJ_LAGEN[j.fjarr.lage];
  // Klienten avslutade utan att säga hur det gick.
  if (j.klar && ["vantar", "kor"].includes(j.fjarr.lage)) return mjEl("span", "badge unknown", "avslutat");
  return mjEl("span", `badge ${klass}`, text);
}

function fjKo(jobb, dator) {
  return jobb.filter((j) => fjVantar(j) && j.fjarr.dator === dator).sort((a, b) => a.konr - b.konr);
}

function fjOrsak(j) {
  const fore = fjKo(mjJobb.pagaende, j.fjarr.dator).filter((x) => !x.tyst && x.konr < j.konr).length;
  const orsak = j.fjarr.vantar_pa
    || (j.fjarr.dator === FJ_DATOR && fjBrytare && !fjBrytare.pa ? `${FJ_DATOR} är avslagen här på sidan`
      : fore ? `${fore} jobb före i kön` : "jobbet står först och startar strax");
  return mjEl("p", "fj-orsak", mjEl("strong", "", "Väntar på: "), orsak);
}

function fjGpu(j) {
  const g = j.fjarr.gpu;
  if (!g || fjSlutat(j)) return null;
  const delar = [];
  if (g.anvant_mb !== null) delar.push(`${fjTal(g.anvant_mb)} MB använt`);
  if (g.fritt_mb !== null) delar.push(`${fjTal(g.fritt_mb)} MB ledigt`);
  if (g.belastning !== null) delar.push(`belastning ${fjTal(g.belastning)} %`);
  return delar.length ? mjEl("p", "ep-meta muted", `Grafikkort: ${delar.join(" · ")}`) : null;
}

function fjSlutbild(j) {
  // Previews kommer nyast först, så den första svarsbilden är den sista.
  return j.fjarr && j.klar ? j.previews.find((p) => p.svar.bild) : undefined;
}

function fjResultat(url) {
  let u;
  try {
    u = new URL(url);
  } catch (_) {
    return null;
  }
  if (!["http:", "https:"].includes(u.protocol)) return null;
  const a = mjEl("a", "fj-resultat", "Öppna resultatet");
  a.href = u.href;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

function fjAvbrytKnapp(j) {
  const knapp = mjEl("button", "fj-avbryt outline", j.avbryt_begard ? "Avbryter…" : "Avbryt jobbet");
  knapp.type = "button";
  knapp.disabled = Boolean(j.avbryt_begard);
  knapp.dataset.avbryt = j.uuid;
  knapp.dataset.nyckel = `avbryt-${j.uuid}`;
  return knapp;
}

function fjSlut(j) {
  const delar = [];
  if (j.fjarr.logg.length) {
    const logg = mjEl("pre", "fj-logg", j.fjarr.logg.join("\n"));
    logg.dataset.scroll = `logg-${j.uuid}`;
    logg.tabIndex = 0;
    logg.setAttribute("aria-label", "Senaste loggraderna");
    delar.push(fjSlutat(j) ? mjUtfallbar(`logg-${j.uuid}`, "Logg", logg) : logg);
  }
  if (j.fjarr.resultat) delar.push(fjResultat(j.fjarr.resultat));
  if (!fjSlutat(j) && ["vantar", "kor"].includes(j.fjarr.lage)) delar.push(fjAvbrytKnapp(j));
  return delar;
}

function fjRitaJobb(jobb) {
  const ko = jobb.filter(fjVantar).sort((a, b) => a.konr - b.konr);
  const kor = jobb.filter((j) => !fjVantar(j));
  for (const [id, rubrik, lista, tomt] of [
    ["fj-ko", "Kö", ko, "Inga jobb väntar."],
    ["fj-kor", "Pågående fjärrjobb", kor, "Inga fjärrjobb körs."],
  ]) {
    document.getElementById(`${id}-rubrik`).textContent = lista.length ? `${rubrik} (${lista.length})` : rubrik;
    document.getElementById(id).replaceChildren(...(lista.length ? lista.map(mjJobbNod) : [mjMeta(tomt)]));
  }
}

// ---- Val och bekräftelser ----

// Svarar med det valda värdet, eller null när rutan stängs utan val.
function fjFraga(titel, text, val) {
  document.getElementById("fj-dlg-titel").textContent = titel;
  document.getElementById("fj-dlg-text").textContent = text;
  return new Promise((klart) => {
    const knappar = val.map(([varde, etikett, klass]) => {
      const knapp = mjEl("button", klass, etikett);
      knapp.type = "button";
      knapp.addEventListener("click", () => FJ_DLG.close(varde));
      return knapp;
    });
    document.getElementById("fj-dlg-val").replaceChildren(...knappar);
    FJ_DLG.returnValue = "";
    FJ_DLG.addEventListener("close", () => klart(FJ_DLG.returnValue || null), { once: true });
    FJ_DLG.showModal();
  });
}

FJ_DLG.addEventListener("click", (e) => { if (e.target === FJ_DLG) FJ_DLG.close(""); });

async function fjAvbryt(uuid) {
  const j = mjJobb.pagaende.find((x) => x.uuid === uuid);
  if (!j) return;
  const val = await fjFraga("Avbryta jobbet?", `${j.beskrivning} på ${j.fjarr.dator}. Det som är gjort hittills kan gå förlorat.`,
    [["avbryt", "Avbryt jobbet", "fara"], ["", "Låt det fortsätta", "secondary outline"]]);
  if (val !== "avbryt") return;
  try {
    fjVisaFel("");
    await apiFetch(`/api/modelljobb/${encodeURIComponent(uuid)}/avbryt`, { method: "POST" });
  } catch (err) {
    fjVisaFel(`Jobbet kunde inte avbrytas: ${err.message}`);
  }
  await mjHamtaJobb();
}

document.addEventListener("click", (e) => {
  const knapp = e.target.closest("[data-avbryt]");
  if (knapp) fjAvbryt(knapp.dataset.avbryt);
});

// ---- Brytaren ----

function fjRitaBrytare() {
  FJ_BRYTARE.disabled = fjBrytare === null;
  FJ_BRYTARE.checked = Boolean(fjBrytare?.pa);
  document.getElementById("fj-brytare-lage").textContent = fjBrytare === null ? "okänt" : fjBrytare.pa ? "på" : "av";
}

async function fjHamtaBrytare() {
  if (FJ_BRYTARE.dataset.andrar) return;
  try {
    const svar = await apiFetch("/api/fjarrjobb/brytare");
    if (FJ_BRYTARE.dataset.andrar) return; // Rasmus hann trycka under hämtningen.
    fjBrytare = svar;
  } catch (_) {
    fjBrytare = null; // Jobbhämtningen visar felet. Brytaren får inte visa ett gammalt läge.
  }
  fjRitaBrytare();
}

async function fjSlaAv() {
  // Listan kan vara fem sekunder gammal, så fråga vad som kör just nu.
  mjJobb = await apiFetch("/api/modelljobb");
  mjRita();
  const kor = mjJobb.pagaende.filter((j) => j.fjarr && j.fjarr.dator === FJ_DATOR && j.fjarr.lage === "kor");
  if (!kor.length) return "klart";
  const flera = kor.length > 1;
  return fjFraga(`Slå av ${FJ_DATOR}?`,
    `${flera ? `${kor.length} jobb körs` : "Ett jobb körs"} just nu: ${kor.map((j) => j.beskrivning).join(", ")}. Väntande jobb ligger kvar i kön.`,
    [["klart", flera ? "Låt jobben bli klara" : "Låt jobbet bli klart", ""], ["avbryt", "Avbryt nu", "fara"],
      ["", "Ångra", "secondary outline"]]);
}

FJ_BRYTARE.addEventListener("change", async () => {
  const pa = FJ_BRYTARE.checked;
  FJ_BRYTARE.dataset.andrar = "1";
  fjRitaBrytare(); // Visar det sparade läget tills servern bekräftat bytet.
  FJ_BRYTARE.disabled = true;
  try {
    fjVisaFel("");
    const pagaende = pa ? "klart" : await fjSlaAv();
    if (pagaende) {
      fjBrytare = await apiFetch("/api/fjarrjobb/brytare", { method: "PUT", body: JSON.stringify({ pa, pagaende }) });
      await mjHamtaJobb();
    }
  } catch (err) {
    fjVisaFel(`Brytaren kunde inte ändras: ${err.message}`);
  } finally {
    delete FJ_BRYTARE.dataset.andrar;
    fjRitaBrytare();
    FJ_BRYTARE.focus({ preventScroll: true });
  }
});

// ---- Datorns läge ----

function fjRitaDator(d) {
  const delar = [];
  if (d.svarar === null) delar.push(mjEl("span", "muted", "Frågar datorn..."));
  else delar.push(mjEl("span", `badge ${d.svarar ? "up" : "down"}`, d.svarar ? "svarar" : "avstängd eller onåbar"));
  if (d.gpu && d.gpu.anvant_mb !== null && d.gpu.fritt_mb !== null) {
    const totalt = d.gpu.anvant_mb + d.gpu.fritt_mb;
    delar.push(mjEl("div", "fj-minne", `Grafikminne: ${fjTal(d.gpu.anvant_mb)} av ${fjTal(totalt)} MB, ${fjTal(d.gpu.fritt_mb)} ledigt`,
      mjStapel(totalt ? Math.round(100 * d.gpu.anvant_mb / totalt) : 0, "", "Använt grafikminne")));
  }
  if (d.gpu && d.gpu.belastning !== null) delar.push(mjEl("span", "", `Belastning: ${d.gpu.belastning} %`));
  if (d.fel) delar.push(mjEl("span", "muted", d.fel));
  document.getElementById("fj-dator").replaceChildren(...delar);
}

async function fjHamtaDator() {
  if (document.visibilityState !== "visible") return; // Ingen tittar, så stör inte datorn.
  try {
    fjRitaDator(await apiFetch("/api/fjarrjobb/dator"));
  } catch (err) {
    document.getElementById("fj-dator").replaceChildren(mjEl("span", "varning", `Datorns läge gick inte att hämta: ${err.message}`));
  }
}

document.addEventListener("visibilitychange", fjHamtaDator);
