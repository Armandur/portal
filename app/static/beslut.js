// Beslutsvyn. Ritar allt ur GET /api/beslut/{slug}. Text från definitionen
// och svaren går alltid via textContent, aldrig som HTML-sträng.
"use strict";

const SLUG = document.querySelector("main").dataset.slug;
const API = `/api/beslut/${encodeURIComponent(SLUG)}`;
const JA_NEJ = [["ja", "Ja, enligt förslaget"], ["nej", "Nej"], ["vet-ej", "Vet inte än"]];
const $ = (s) => document.querySelector(s);
const bildvisare = $("#bildvisare");

bildvisare.addEventListener("click", (event) => {
  if (event.target === bildvisare) bildvisare.close();
});

let vy = null;
let osparat = 0;
// Sparningarna går en i taget. En kommentar som sparas när fältet lämnas ska
// vara framme innan valet från samma tryck skickas, annars kan svaret på valet
// rita om rutan med den gamla texten.
let ko = Promise.resolve();

function el(tagg, klass, text) {
  const e = document.createElement(tagg);
  if (klass) e.className = klass;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

function rad(klass, etikett, text) {
  const p = el("p", klass);
  p.append(el("span", "etikett", etikett + " "), document.createTextNode(text));
  return p;
}

function tid(iso) {
  return iso ? iso.slice(0, 16).replace("T", " ") : "";
}

function agentRuta(text, nyckel) {
  const c = el("div", "agent");
  c.dataset.agent = nyckel;
  c.append(el("span", "etikett", (vy.agentnamn || "Agenten") + " svarar:"), document.createTextNode(text));
  return c;
}

function huvud() {
  document.title = vy.titel + " - beslut";
  $("#titel").textContent = vy.titel;
  const under = $("#under");
  under.replaceChildren();
  const delar = [vy.underrubrik, vy.task_ref && (vy.task_ref + (vy.project ? " i " + vy.project : ""))]
    .filter(Boolean);
  if (delar.length) under.append(document.createTextNode(delar.join(" · ") + " "));
  const u = vy.underlag || {};
  if (u.url && /^https?:\/\//i.test(u.url)) {
    const a = el("a", "", u.text || "Hela underlaget");
    a.href = u.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    under.append(a);
  }
  $("#ingress").textContent = vy.ingress || "";
  $("#stangd").hidden = !vy.closed_at;
}

function valknapp(id, s, val, etikett, rek, foljd) {
  const knapp = el("button", "", etikett);
  knapp.type = "button";
  knapp.dataset.val = val;
  knapp.setAttribute("aria-pressed", String(s.val === val));
  knapp.disabled = Boolean(vy.closed_at);
  if (rek) knapp.append(el("span", "rek", "Rekommenderas"));
  if (foljd) knapp.append(el("small", "", foljd));
  knapp.addEventListener("click", () => spara(id, { val: s.val === val ? "" : val }));
  return knapp;
}

function tumnagel(post, text) {
  const alt = post.bildtext ?? text;
  const knapp = el("button", "tumnagel");
  knapp.type = "button";
  knapp.setAttribute("aria-label", "Visa större bild" + (alt ? ": " + alt : ""));
  knapp.setAttribute("aria-haspopup", "dialog");
  const bild = el("img");
  bild.src = post.bild;
  bild.alt = alt;
  knapp.append(bild);
  knapp.addEventListener("click", () => {
    const stor = bildvisare.querySelector("img");
    stor.src = post.bild;
    stor.alt = alt;
    bildvisare.showModal();
  });
  return knapp;
}

function kortKlass(k) {
  const v = k.svar.val;
  if (!v) return "";
  if (v === "ja" || v === "nej" || v === "vet-ej") return v;
  return "valt";
}

function ritaKort(k) {
  const id = k.id;
  const s = k.svar;
  const kort = el("article", "beslut " + kortKlass(k));
  kort.append(el("h2", "", k.titel));
  if (k.forslag) kort.append(rad("forslag", k.alternativ ? "Bakgrund:" : "Förslag:", k.forslag));
  if (k.bild) kort.append(tumnagel(k, k.forslag));
  if (k.foljd) kort.append(rad("foljd", "Följd:", k.foljd));
  if (k.andrat_efter_svar) kort.append(el("p", "andrat", "Kortet ändrat efter ditt svar. Läs det igen."));

  const val = el("div", k.alternativ ? "val flerval" : "val");
  val.setAttribute("role", "group");
  val.setAttribute("aria-label", "Svar på " + k.titel);
  if (k.alternativ) {
    for (const a of k.alternativ) {
      const knapp = valknapp(id, s, a.id, a.text, a.rekommenderat, a.foljd);
      if (a.bild) {
        const rad = el("div", "alternativ-med-bild");
        rad.append(tumnagel(a, a.text), knapp);
        val.append(rad);
      } else {
        val.append(knapp);
      }
    }
    val.append(valknapp(id, s, "vet-ej", "Vet inte än"));
  } else {
    for (const [v, text] of JA_NEJ) val.append(valknapp(id, s, v, text));
  }
  kort.append(val);

  const ta = el("textarea");
  ta.placeholder = "Kommentar eller fråga";
  ta.value = s.kommentar || "";
  ta.disabled = Boolean(vy.closed_at);
  ta.setAttribute("aria-label", "Kommentar till " + k.titel);
  ta.addEventListener("input", () => { s.kommentar = ta.value; });
  autospara(ta, id, () => spara(id, { kommentar: ta.value }, false));
  kort.append(ta);

  const st = el("div", "status", s.andrad ? "Sparat " + tid(s.andrad) : "");
  st.id = "status-" + id;
  kort.append(st);
  if (s.agent) kort.append(agentRuta(s.agent, id));
  return kort;
}

// Sparar en stund efter sista tangenttrycket, och direkt när fältet lämnas.
function autospara(ta, id, skicka) {
  let vanta = null;
  const nu = () => { if (vanta) { clearTimeout(vanta); vanta = null; skicka(); } };
  ta.addEventListener("input", () => {
    if (!vanta) osparat++;
    clearTimeout(vanta);
    status(id, "Sparar…");
    vanta = setTimeout(nu, 700);
  });
  ta.addEventListener("blur", nu);
}

function rita() {
  huvud();
  $("#lista").replaceChildren(...vy.beslut.map(ritaKort));
  const hela = $("#hela-text");
  if (document.activeElement !== hela) hela.value = vy.kommentar || "";
  hela.disabled = Boolean(vy.closed_at);
  $("#status-hela").textContent = vy.kommentar_andrad ? "Sparat " + tid(vy.kommentar_andrad) : "";
  $("#hela-agent").replaceChildren(...(vy.agent ? [agentRuta(vy.agent, "hela")] : []));
  lyssnarRad();
  sammanfatta();
}

function status(id, text, fel = false) {
  const e = document.getElementById("status-" + id);
  if (e) { e.textContent = text; e.classList.toggle("fel", fel); }
}

function sammanfatta() {
  const m = vy.summary;
  const delar = [`${m.ja} ja`, `${m.nej} nej`];
  if (m.valt) delar.push(`${m.valt} valda`);
  delar.push(`${m.vet_ej} vet inte`, `${m.obesvarade} obesvarade`);
  $("#sammanfattning").textContent = delar.join(" · ");
}

function rakna() {
  const m = { total: vy.beslut.length, ja: 0, nej: 0, valt: 0, vet_ej: 0, obesvarade: 0 };
  for (const k of vy.beslut) {
    const v = k.svar.val;
    if (v === "ja" || v === "nej") m[v]++;
    else if (v === "vet-ej") m.vet_ej++;
    else if (v) m.valt++;
    else m.obesvarade++;
  }
  vy.summary = m;
}

function spara(id, andring, ritaOm = true) {
  ko = ko.then(() => sparaNu(id, andring, ritaOm));
  return ko;
}

// Skickar bara fältet som ändrats. Servern behåller det andra.
async function sparaNu(id, andring, ritaOm) {
  const k = vy.beslut.find((b) => b.id === id);
  try {
    const svar = await apiFetch(`${API}/svar`, { method: "POST", body: JSON.stringify({ kort: id, ...andring }) });
    Object.assign(k, svar);
    rakna();
    if (ritaOm) rita();
    else { status(id, "Sparat " + tid(k.svar.andrad)); sammanfatta(); }
  } catch (fel) {
    status(id, "Kunde inte spara. Försök igen. (" + fel.message + ")", true);
  } finally {
    if (!ritaOm) osparat = Math.max(0, osparat - 1);
  }
}

function sparaHela() {
  ko = ko.then(sparaHelaNu);
  return ko;
}

async function sparaHelaNu() {
  try {
    const svar = await apiFetch(`${API}/kommentar`, {
      method: "POST", body: JSON.stringify({ kommentar: $("#hela-text").value }),
    });
    Object.assign(vy, svar);
    status("hela", "Sparat " + tid(svar.kommentar_andrad));
  } catch (fel) {
    status("hela", "Kunde inte spara. Försök igen. (" + fel.message + ")", true);
  } finally {
    osparat = Math.max(0, osparat - 1);
  }
}

autospara($("#hela-text"), "hela", sparaHela);

// Visar om någon agent kör `svc beslut vanta` just nu, så Rasmus vet om
// knappen når fram eller om han ska skriva i chatten.
function lyssnarRad(skickat) {
  const rad = $("#lyssnar");
  const namn = vy.lyssnar_namn || vy.agentnamn || "Agenten";
  const delar = [];
  if (skickat) {
    delar.push("Skickat " + tid(skickat) + ".");
    delar.push(vy.lyssnar ? namn + " har fått beskedet."
      : "Ingen agent lyssnade, så säg till i chatten.");
  } else {
    if (vy.skickad_at) delar.push("Senast skickat " + tid(vy.skickad_at) + ".");
    delar.push(vy.lyssnar ? namn + " lyssnar och får besked direkt."
      : "Ingen agent lyssnar just nu. Säg till i chatten i stället.");
  }
  rad.textContent = delar.join(" ");
  rad.classList.toggle("lyssnar-ja", vy.lyssnar);
  $("#skicka").disabled = Boolean(vy.closed_at);
}

$("#skicka").addEventListener("click", async () => {
  const knapp = $("#skicka");
  knapp.disabled = true;
  knapp.setAttribute("aria-busy", "true");
  // Lämna rutan först, så en kommentar som skrivs nu sparas före beskedet.
  if (document.activeElement?.tagName === "TEXTAREA") document.activeElement.blur();
  try {
    await ko;
    const svar = await apiFetch(`${API}/skicka`, { method: "POST" });
    Object.assign(vy, svar);
    lyssnarRad(svar.skickad_at);
    snabbTill = Date.now() + SNABB_MS;
    planera(3000);
  } catch (fel) {
    $("#lyssnar").textContent = "Kunde inte skicka. Försök igen. (" + fel.message + ")";
  } finally {
    knapp.removeAttribute("aria-busy");
    knapp.disabled = Boolean(vy.closed_at);
  }
});

async function ladda() {
  try {
    vy = await apiFetch(API);
    rita();
  } catch (fel) {
    $("#sammanfattning").textContent = "Kunde inte läsa besluten. Ladda om sidan om en stund.";
  }
}

ladda();
// Agentens svar och omskrivna kort dyker upp utan omladdning. Inget ritas om
// medan något skrivs, annars försvinner texten under fingrarna.
// Efter Skicka till agenten hämtar sidan oftare en stund, så svaret syns
// inom några sekunder i stället för inom en kvart minut.
const SNABB_MS = 3 * 60 * 1000;
let snabbTill = 0;
let nasta = null;

function planera(ms) {
  clearTimeout(nasta);
  nasta = setTimeout(hamtaIgen, ms);
}

// När varje agentsvar senast ändrades, per kort och för hela vyn.
function agentTider(v) {
  const tider = { hela: v.agent ? v.agent_andrad : null };
  for (const k of v.beslut) tider[k.id] = k.svar.agent ? k.svar.agent_andrad : null;
  return tider;
}

// Nya eller ändrade agentsvar blinkar till och får etiketten Nytt. Sidan
// skrollar till det första, så Rasmus ser att svaret kommit.
function visaNya(forra) {
  const nu = agentTider(vy);
  const nya = Object.keys(nu).filter((k) => nu[k] && nu[k] !== forra[k]);
  const rutor = nya.map((k) => document.querySelector(`.agent[data-agent="${CSS.escape(k)}"]`)).filter(Boolean);
  for (const ruta of rutor) {
    ruta.classList.add("ny");
    ruta.querySelector(".etikett").append(el("span", "ny-tagg", "Nytt"));
  }
  if (rutor.length) {
    const lugnt = matchMedia("(prefers-reduced-motion: reduce)").matches;
    rutor[0].scrollIntoView({ behavior: lugnt ? "auto" : "smooth", block: "center" });
  }
}

async function hamtaIgen() {
  if (vy && osparat === 0 && document.activeElement?.tagName !== "TEXTAREA" && !bildvisare.open) {
    try {
      const nytt = await apiFetch(API);
      if (JSON.stringify(nytt) !== JSON.stringify(vy)) {
        const forra = agentTider(vy);
        vy = nytt;
        rita();
        visaNya(forra);
      }
    } catch (fel) {
      console.warn("Omladdningen misslyckades:", fel);
    }
  }
  planera(Date.now() < snabbTill ? 3000 : 15000);
}
planera(15000);
