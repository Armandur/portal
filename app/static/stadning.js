const stadning = document.querySelector(".stadning");
const lage = document.getElementById("stadning-lage");
const besked = document.getElementById("stadning-besked");
const atgardsrad = document.getElementById("stadning-atgarder");
const massknapp = document.getElementById("ta-bort-markerade");
const dialog = document.getElementById("stadning-dialog");
const dialogposter = document.getElementById("stadning-dialog-poster");
const avbryt = document.getElementById("stadning-avbryt");
const bekrafta = document.getElementById("stadning-bekrafta");
const rubrik = document.querySelector("h1");
let sparar = false;
let vantande = null;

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

function visaMarkering() {
  const antal = markerade().length;
  atgardsrad.hidden = antal === 0;
  massknapp.textContent = `Ta bort markerade (${antal})`;
}

function rensaMarkering() {
  for (const kryss of stadning.querySelectorAll('input[type="checkbox"]')) kryss.checked = false;
  visaMarkering();
}

function rad(post) {
  const nod = element("li", "");
  nod.dataset.post = post.name;
  nod.post = post;
  const innehall = element("div", "");
  innehall.className = "stadning-post share-select";
  if (post.grupp === "dod" && !post.behall) {
    const kryss = document.createElement("input");
    kryss.type = "checkbox";
    kryss.autocomplete = "off";
    kryss.setAttribute("aria-label", `Markera ${post.name}`);
    const etikett = element("label", "");
    etikett.append(kryss);
    kryss.addEventListener("change", visaMarkering);
    innehall.append(etikett);
  }
  const uppgifter = element("div", "");
  const namn = element("strong", post.name);
  namn.tabIndex = -1;
  uppgifter.append(namn, element("p", `${post.project} · ${post.port === null ? "Ingen port" : `Port ${post.port}`}`));
  if (post.skal) uppgifter.append(element("p", `${post.skal} Läget har varat ${post.tid}.`));
  if (post.stopp) {
    const processer = post.pids.join(", ");
    uppgifter.append(element("p", `${post.stopp} PID ${processer}.`));
  }
  innehall.append(uppgifter);
  const knappar = element("div", "");
  knappar.className = "stadning-knappar";
  if (post.behall) {
    knappar.append(knapp("Ångra behåll", "secondary outline", () => spara("angra", [post])));
  } else {
    if (post.grupp === "dod") {
      knappar.append(knapp("Ta bort posten", "outline secondary", event => bekräfta([post], event.currentTarget)));
    }
    knappar.append(knapp("Behåll", "secondary outline", () => spara("behall", [post])));
  }
  nod.append(innehall, knappar);
  return nod;
}

function rita(data) {
  const grupper = {
    dod: data.forslag.filter(post => post.grupp === "dod"),
    testserver: data.forslag.filter(post => post.grupp === "testserver"),
    behallda: data.behallda,
  };
  for (const [id, poster] of Object.entries(grupper)) {
    const sektion = document.getElementById(id);
    sektion.querySelector("ul").replaceChildren(...poster.map(rad));
    sektion.hidden = poster.length === 0;
  }
  lage.textContent = data.fel || (data.forslag.length === 0 ? "Inga städförslag just nu." : "");
  stadning.setAttribute("aria-busy", "false");
  visaMarkering();
}

function bekräfta(poster, knapp) {
  if (!poster.length || sparar) return;
  vantande = { poster, knapp };
  dialogposter.replaceChildren(...poster.map(post => element("li", post.name)));
  dialog.showModal();
  avbryt.focus();
}

async function spara(atgard, poster) {
  if (sparar) return;
  sparar = true;
  const namn = new Set(poster.map(post => post.name));
  const rader = [...stadning.querySelectorAll("li[data-post]")];
  const index = rader.findIndex(nod => namn.has(nod.dataset.post));
  const grannar = [...rader.slice(index + 1), ...rader.slice(0, index).reverse()]
    .map(nod => nod.dataset.post).filter(grannnamn => !namn.has(grannnamn));
  stadning.setAttribute("aria-busy", "true");
  for (const kontroll of stadning.querySelectorAll("button, input")) kontroll.disabled = true;
  try {
    const svar = await fetch("/api/stadning", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ atgard, poster }),
    });
    const data = await svar.json();
    if (!Array.isArray(data.forslag)) throw new Error();
    rita(data);
    const antal = poster.length;
    const meddelande = {
      "ta-bort": antal === 1 ? "Portalen tog bort posten." : `Portalen tog bort ${antal} poster.`,
      behall: "Portalen behöll posten.",
      angra: "Portalen ångrade Behåll.",
    };
    besked.textContent = data.fel ? "" : meddelande[atgard];
    const fokusnamn = atgard === "ta-bort" && !data.fel ? grannar : [...namn, ...grannar];
    const nyaRader = [...stadning.querySelectorAll("li[data-post]")];
    const mal = fokusnamn.map(namn => nyaRader.find(nod => nod.dataset.post === namn)).find(Boolean);
    (mal?.querySelector("strong") || rubrik).focus();
  } catch {
    besked.textContent = "Portalen kunde inte slutföra åtgärden. Ladda om sidan och kontrollera listan.";
  } finally {
    for (const kontroll of stadning.querySelectorAll("button, input")) kontroll.disabled = false;
    stadning.setAttribute("aria-busy", "false");
    sparar = false;
  }
}

async function ladda() {
  try {
    const svar = await fetch("/api/stadning");
    if (!svar.ok) throw new Error();
    rita(await svar.json());
  } catch {
    rita({ forslag: [], behallda: [], fel: "Portalen kunde inte hämta städförslagen. Ladda om sidan." });
  }
}

massknapp.addEventListener("click", () => bekräfta(markerade(), massknapp));
avbryt.addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  vantande?.knapp.focus();
  vantande = null;
});
bekrafta.addEventListener("click", () => {
  const poster = vantande.poster;
  vantande = null;
  dialog.close();
  spara("ta-bort", poster);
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
ladda();
