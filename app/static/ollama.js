// Startsidans sammanfattning av Datorkraft. Allt som går att ändra ligger på
// /datorkraft. Ingen sondering här, så en nedsläckt maskin inte fördröjer.

function dkRad(etikett, text) {
  return `<li><strong>${escapeHtml(etikett)}</strong> ${escapeHtml(text)}</li>`;
}

async function laddaDatorkraft() {
  const ruta = document.getElementById("ollama-endpoints");
  try {
    const [datorer, jobb] = await Promise.all(
      [apiFetch("/api/datorkraft/datorer"), apiFetch("/api/datorkraft/jobb?antal=0")]);
    const vantar = jobb.pagaende.filter((j) => j.fjarr && j.fjarr.lage === "vantar").length;
    const aktiva = datorer.flatMap((d) => d.tjanster).filter((t) => t.is_active);
    const brytare = datorer.filter((d) => d.tar_fjarrjobb)
      .map((d) => dkRad(d.namn, d.brytare.pa ? "tar emot jobb" : "tar inte emot jobb"));
    ruta.innerHTML = `<p>${jobb.pagaende.length - vantar} jobb kör och ${vantar} väntar.</p><ul>${
      brytare.join("")}${aktiva.map((t) => dkRad(t.typ, `går till ${t.name}`)).join("")}</ul>`;
  } catch (err) {
    ruta.innerHTML = `<p class="muted">Kunde inte hämta datorerna: ${escapeHtml(err.message)}</p>`;
  }
}

laddaDatorkraft();
setInterval(laddaDatorkraft, 30000);
