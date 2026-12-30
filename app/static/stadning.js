const stadning = document.querySelector(".stadning");
const lage = document.getElementById("stadning-lage");
const forsok = document.getElementById("stadning-forsok");
const besked = document.getElementById("stadning-besked");
const meddelanderad = document.getElementById("stadning-meddelande");
const stangBesked = document.getElementById("stadning-stang-besked");
const atgardsrad = document.getElementById("stadning-atgarder");
const massknapp = document.getElementById("ta-bort-markerade");
const dialog = document.getElementById("stadning-dialog");
const dialogrubrik = document.getElementById("stadning-dialog-rubrik");
const dialogposter = document.getElementById("stadning-dialog-poster");
const rulltips = document.getElementById("stadning-rulltips");
const avbryt = document.getElementById("stadning-avbryt");
const bekrafta = document.getElementById("stadning-bekrafta");
const rubrik = document.querySelector("h1");
let sparar = false;
let vantande = null;
let beskedsfokus = rubrik;

function element(tag, text) {
  const nod = document.createElement(tag);
  nod.textContent = text;
  return nod;
}

function knapp(text, stil, klick) {
  const nod = element("button", text);
  nod.type = "button";
  nod.className = stil;
  nod.addEventListener("click", klick);
  return nod;
}

function markerade() {
  return [...stadning.querySelectorAll('input[type="checkbox"]:checked')].map(
    input => input.closest("li").post,
  );
}

function postnyckel(post) {
  return JSON.stringify([post.id, post.version, post.grupp, post.skal]);
}

function matAtgardsrad() {
  const hojd = Math.ceil(atgardsrad.getBoundingClientRect().height);
  document.documentElement.style.setProperty("--stadning-lada", `${hojd}px`);
}

function visaAtgardsrad() {
  const antal = markerade().length;
  massknapp.hidden = antal === 0;
  massknapp.textContent = `Ta bort markerade (${antal})`;
  meddelanderad.hidden = !besked.textContent;
  atgardsrad.hidden = massknapp.hidden && meddelanderad.hidden;
  matAtgardsrad();
}

function visaBesked(text = "") {
  besked.textContent = text;
  visaAtgardsrad();
}

function rensaMarkering() {
  for (const kryss of stadning.querySelectorAll('input[type="checkbox"]')) kryss.checked = false;
  visaBesked();
}

function rad(post, valda) {
  const nod = element("li", "");
  nod.dataset.post = post.name;
  nod.post = post;
  const innehall = element("div", "");
  innehall.className = "stadning-post share-select";
  if (post.grupp === "dod" && !post.behall) {
    const kryss = document.createElement("input");
    kryss.type = "checkbox";
    kryss.autocomplete = "off";
    kryss.checked = valda.has(postnyckel(post));
    kryss.setAttribute("aria-label", `Markera ${post.name}`);
    const etikett = element("label", "");
    etikett.append(kryss);
    kryss.addEventListener("change", () => visaBesked());
    innehall.append(etikett);
  }
  const uppgifter = element("div", "");
  const namn = element("strong", post.name);
  namn.tabIndex = -1;
  uppgifter.append(namn, element("p", `${post.project} · ${post.port === null ? "Ingen port" : `Port ${post.port}`}`));
  if (post.skal) {
    const tid = post.upptackt ? `Portalen upptäckte det ${post.upptackt}.` : `Läget har varat ${post.tid}.`;
    uppgifter.append(element("p", `${post.skal} ${tid}`));
  }
  for (const uppgift of post.stoppuppgifter || []) {
    const stopp = element("p", "");
    if (uppgift.kommando) {
      stopp.append(element("code", uppgift.kommando));
    } else {
      stopp.textContent = uppgift.program ? `${uppgift.program}, PID ${uppgift.pid}` : `PID ${uppgift.pid}`;
    }
    uppgifter.append(stopp);
  }
  if (post.stoppuppgifter?.some(uppgift => !uppgift.kommando)) {
    uppgifter.append(element("p", "Portalen har inget säkert stoppkommando. Kontrollera vem som äger processen och stoppa bara den."));
  }
  innehall.append(uppgifter);
  const knappar = element("div", "");
  knappar.className = "stadning-knappar";
  if (post.behall) {
    knappar.append(knapp("Ångra behåll", "secondary outline", event => spara("angra", [post], event.currentTarget)));
  } else {
    if (post.grupp === "dod") {
      knappar.append(knapp("Ta bort posten", "outline secondary", event => bekräfta([post], event.currentTarget)));
    }
    knappar.append(knapp("Behåll", "secondary outline", event => spara("behall", [post], event.currentTarget)));
  }
  nod.append(innehall, knappar);
  return nod;
}

function rita(data, valda = new Set()) {
  const grupper = {
    dod: data.forslag.filter(post => post.grupp === "dod"),
    testserver: data.forslag.filter(post => post.grupp === "testserver"),
    behallda: data.behallda,
  };
  for (const [id, poster] of Object.entries(grupper)) {
    const sektion = document.getElementById(id);
    sektion.querySelector("ul").replaceChildren(...poster.map(post => rad(post, valda)));
    sektion.hidden = poster.length === 0;
  }
  lage.textContent = data.fel || (data.forslag.length === 0 ? "Inga städförslag just nu." : "");
  lage.hidden = !lage.textContent;
  forsok.hidden = !data.fel;
  visaAtgardsrad();
}

function bekräfta(poster, knapp) {
  if (!poster.length || sparar) return;
  vantande = { poster, knapp };
  dialogrubrik.textContent = `Ta bort ${poster.length === 1 ? "1 post" : `${poster.length} poster`} från registret?`;
  dialogposter.replaceChildren(...poster.map(post => element("li", post.name)));
  dialogposter.scrollTop = 0;
  dialog.showModal();
  const rullbar = dialogposter.scrollHeight > dialogposter.clientHeight;
  rulltips.hidden = !rullbar;
  dialogposter.tabIndex = rullbar ? 0 : -1;
  avbryt.focus();
}

async function spara(atgard, poster, startknapp) {
  if (sparar) return;
  sparar = true;
  const scrollY = window.scrollY;
  const valda = new Set(markerade().map(postnyckel));
  const berorda = new Set(poster.map(postnyckel));
  const rader = [...stadning.querySelectorAll("li[data-post]")];
  const index = rader.findIndex(nod => berorda.has(postnyckel(nod.post)));
  const grannar = [...rader.slice(index + 1), ...rader.slice(0, index).reverse()]
    .map(nod => postnyckel(nod.post)).filter(nyckel => !berorda.has(nyckel));
  let fokus = startknapp;
  stadning.setAttribute("aria-busy", "true");
  for (const kontroll of stadning.querySelectorAll("button, input")) kontroll.disabled = true;
  try {
    const svar = await fetch("/api/stadning", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ atgard, poster }),
    });
    const data = await svar.json();
    if (Array.isArray(data.forslag) && (svar.ok || svar.status === 409)) {
      rita({ ...data, fel: null }, valda);
      const nyaRader = [...stadning.querySelectorAll("li[data-post]")];
      const sokordning = svar.ok ? grannar : [...berorda, ...grannar];
      const nasta = sokordning.map(nyckel => nyaRader.find(nod => postnyckel(nod.post) === nyckel)).find(Boolean);
      fokus = nasta?.querySelector("strong") || rubrik;
    }
    const antal = poster.length;
    const meddelande = {
      "ta-bort": antal === 1 ? "Portalen tog bort posten." : `Portalen tog bort ${antal} poster.`,
      behall: "Portalen behöll posten.",
      angra: "Portalen ångrade Behåll.",
    };
    visaBesked(data.fel || data.detail || (svar.ok ? meddelande[atgard] : "Portalen kunde inte slutföra åtgärden."));
  } catch {
    visaBesked("Portalen kunde inte slutföra åtgärden. Försök igen.");
  } finally {
    for (const kontroll of stadning.querySelectorAll("button, input")) kontroll.disabled = false;
    stadning.setAttribute("aria-busy", "false");
    sparar = false;
    beskedsfokus = fokus || rubrik;
    beskedsfokus.focus({ preventScroll: true });
    window.scrollTo({ top: scrollY, behavior: "instant" });
  }
}

async function ladda() {
  stadning.setAttribute("aria-busy", "true");
  const forsokerIgen = document.activeElement === forsok;
  forsok.disabled = true;
  try {
    const svar = await fetch("/api/stadning");
    if (!svar.ok) throw new Error();
    rita(await svar.json());
  } catch {
    rita({ forslag: [], behallda: [], fel: "Portalen kunde inte hämta städförslagen." });
  } finally {
    stadning.setAttribute("aria-busy", "false");
    forsok.disabled = false;
    if (forsokerIgen) (forsok.hidden ? rubrik : forsok).focus();
  }
}

stangBesked.addEventListener("click", () => {
  visaBesked();
  const mal = !massknapp.hidden ? massknapp : beskedsfokus.isConnected ? beskedsfokus : rubrik;
  mal.focus({ preventScroll: true });
});
forsok.addEventListener("click", ladda);
massknapp.addEventListener("click", () => bekräfta(markerade(), massknapp));
avbryt.addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  vantande?.knapp.focus();
  vantande = null;
});
bekrafta.addEventListener("click", () => {
  const { poster, knapp } = vantande;
  vantande = null;
  dialog.close();
  spara("ta-bort", poster, knapp);
});

window.addEventListener("pagehide", () => {
  vantande = null;
  if (dialog.open) dialog.close();
  rensaMarkering();
});
window.addEventListener("pageshow", event => {
  rensaMarkering();
  if (event.persisted) ladda();
});
new ResizeObserver(matAtgardsrad).observe(atgardsrad);
ladda();
