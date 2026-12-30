// Fjärrjobb på /datorkraft: det jobbkorten visar om kön, loggen och avbrott,
// och dialogen för val och bekräftelser. Portalen begär bara avbrott,
// klienten stoppar själv.

const FJ_DLG = document.getElementById("fj-dlg");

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

// ---- Lån av datorns kärnor och minne ----

const fjGbText = (n) => n.toLocaleString("sv-SE", { maximumFractionDigits: 1 });
const fjKarnor = (n) => `${n} ${n === 1 ? "kärna" : "kärnor"}`;

function fjResurser(r) {
  const delar = [fjKarnor(r.karnor), `${fjGbText(r.minne_gb)} GB minne`];
  if (r.grafikminne_mb) delar.push(`${fjGbText(r.grafikminne_mb / 1024)} GB grafikminne`);
  return `${delar.slice(0, -1).join(", ")} och ${delar.at(-1)}`;
}

// Raden på jobbkortet: vad jobbet lånar, eller vad ett köande jobb behöver.
function fjLan(j) {
  if (!j.fjarr || fjSlutat(j)) return null;
  const lan = dkDator(j.fjarr.dator)?.lan;
  if (!lan) return null;
  const mitt = fjMitt(j);
  if (mitt) return `lånar ${fjResurser(mitt)}`;
  if (!fjVantar(j)) return j.fjarr.behov ? null : "räknas som hela utrymmet, äldre klient";
  return j.fjarr.behov ? `behöver ${fjResurser(j.fjarr.behov)}` : null;
}

// ---- Delar av ett jobbkort, anropade från mjJobbNod ----

const fjDatorer = (j) => (j.fjarr.kan?.length ? j.fjarr.kan.join(" eller ") : j.fjarr.dator);
const fjMitt = (j) => dkDator(j.fjarr.dator)?.lan?.lantagare.find((x) => x.uuid === j.uuid);

// Varför portalen valde datorn, för jobb som kunde köra på flera.
function fjSkal(j) {
  return j.fjarr.skal ? mjEl("p", "ep-meta muted", `Vald dator, ${j.fjarr.skal}`) : null;
}

function fjPlats(j) {
  // Ett väntande jobb är inte bundet till en dator förrän det får sitt lån.
  if (fjVantar(j) && j.fjarr.kan?.length > 1 && !fjMitt(j)) return `väntar på ${fjDatorer(j)}`;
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

// Väntande jobb som vill ha någon av samma datorer, i turordning.
function fjKo(jobb, j) {
  const mina = new Set(j.fjarr.kan?.length ? j.fjarr.kan : [j.fjarr.dator]);
  return jobb.filter((x) => fjVantar(x) && (x.fjarr.kan?.length ? x.fjarr.kan : [x.fjarr.dator])
    .some((d) => mina.has(d))).sort((a, b) => a.konr - b.konr);
}

function fjOrsak(j) {
  const fore = fjKo(mjJobb.pagaende, j).filter((x) => !x.tyst && x.konr < j.konr).length;
  const dator = dkDator(j.fjarr.dator);
  const orsak = j.fjarr.vantar_pa
    || (dator?.brytare && !dator.brytare.pa ? `${dator.namn} är avslagen här på sidan`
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
  const val = await fjFraga("Avbryta jobbet?", `${j.beskrivning} på ${fjVantar(j) ? fjDatorer(j) : j.fjarr.dator}. Det som är gjort hittills kan gå förlorat.`,
    [["avbryt", "Avbryt jobbet", "fara"], ["", "Låt det fortsätta", "secondary outline"]]);
  if (val !== "avbryt") return;
  try {
    fjVisaFel("");
    await apiFetch(`/api/datorkraft/jobb/${encodeURIComponent(uuid)}/avbryt`, { method: "POST" });
  } catch (err) {
    fjVisaFel(`Jobbet kunde inte avbrytas: ${err.message}`);
  }
  await dkHamtaJobb();
}

document.addEventListener("click", (e) => {
  const knapp = e.target.closest("[data-avbryt]");
  if (knapp) fjAvbryt(knapp.dataset.avbryt);
});
