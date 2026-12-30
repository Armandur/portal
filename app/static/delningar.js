const shareGroups = document.getElementById("share-groups");
const shareSearch = document.getElementById("shares-search");
const shareCount = document.getElementById("shares-count");
const shareMessage = document.getElementById("shares-message");
const shareFeedback = document.getElementById("shares-feedback");
const dismissMessage = document.getElementById("shares-dismiss");
const emptyShares = document.getElementById("shares-empty");
const deleteSelected = document.getElementById("shares-delete-selected");
const shareDialog = document.getElementById("share-dialog");
const shareForm = document.getElementById("share-dialog-form");
const shareDialogTitle = document.getElementById("share-dialog-title");
const shareDialogItem = document.getElementById("share-dialog-item");
const shareDialogDescription = document.getElementById("share-dialog-description");
const shareConfirm = document.getElementById("share-dialog-confirm");
const shareDays = document.getElementById("share-days");
const shareQuick = document.getElementById("share-quick");
const shareCancel = document.getElementById("share-dialog-cancel");

const pageSize = 25;
const pageLimits = new WeakMap();
let pendingAction;
let saving = false;

function shareLabel(count) {
  return `${count} ${count === 1 ? "delning" : "delningar"}`;
}

function updateShareFeedback() {
  shareFeedback.hidden = shareMessage.hidden && deleteSelected.hidden;
}

function shareStatus(message) {
  shareMessage.textContent = message;
  shareMessage.hidden = !message;
  dismissMessage.hidden = !message;
  updateShareFeedback();
}

function selectedRows() {
  return Array.from(shareGroups.querySelectorAll("input:checked"), (box) => box.closest("tr"));
}

function updateShareSelection() {
  const count = selectedRows().length;
  deleteSelected.hidden = count === 0;
  deleteSelected.textContent = `Radera markerade (${count})`;
  updateShareFeedback();
}

function filterShares() {
  const terms = shareSearch.value.toLocaleLowerCase("sv").trim().split(/\s+/).filter(Boolean);
  let total = 0;
  let found = 0;
  let shown = 0;
  for (const group of shareGroups.querySelectorAll(".share-group")) {
    let matches = 0;
    const limit = pageLimits.get(group) ?? pageSize;
    for (const row of group.querySelectorAll("tbody tr")) {
      const title = row.querySelector(".share-title").textContent;
      const filename = row.querySelector(".share-filename").textContent;
      const text = `${title} ${filename} ${group.dataset.project}`.toLocaleLowerCase("sv");
      const match = terms.every((term) => text.includes(term));
      if (match) matches += 1;
      row.hidden = !match || matches > limit;
      if (row.hidden) row.querySelector("input").checked = false;
      total += 1;
    }
    group.hidden = matches === 0;
    group.querySelector(".share-more").hidden = matches <= limit;
    found += matches;
    shown += Math.min(matches, limit);
  }

  if (shown < found) {
    shareCount.textContent = `Visar ${shown} av ${shareLabel(found)}`;
  } else {
    shareCount.textContent = found < total ? `${found} av ${shareLabel(total)}` : shareLabel(found);
  }
  emptyShares.textContent = total ? "Inga delningar matchar sökningen." : "Det finns inga aktiva delningar.";
  emptyShares.hidden = found !== 0;
  updateShareSelection();
}

function restoreShareSearch() {
  shareSearch.value = new URL(location.href).searchParams.get("q") || "";
  filterShares();
}

function openShareDialog(action, rows, trigger) {
  if (saving || rows.length === 0) return;
  pendingAction = { action, rows, trigger };
  const extending = action === "extend";
  const single = rows.length === 1;
  shareDialogTitle.textContent = extending ? "Förläng delning" : `Radera ${shareLabel(rows.length)}?`;
  shareDialogItem.textContent = single ? rows[0].querySelector(".share-title").textContent : "";
  shareDialogItem.hidden = !single;
  shareDialogDescription.hidden = extending;
  shareDialogDescription.textContent = single
    ? "Delningslänken slutar fungera direkt."
    : "Delningslänkarna slutar fungera direkt.";
  shareConfirm.textContent = extending ? "Förläng" : "Radera";
  shareConfirm.classList.toggle("share-danger", !extending);
  shareDays.disabled = !extending;
  shareDays.closest("label").hidden = !extending;
  shareQuick.hidden = !extending;
  shareDays.value = "";
  shareDialog.showModal();
  (extending ? shareQuick.querySelector("button") : shareCancel).focus();
}

async function changeShareExpiry(row, extraDays) {
  const share = await apiFetch(`/api/shares/${encodeURIComponent(row.dataset.uid)}`, {
    method: "PATCH",
    body: JSON.stringify({ extra_days: extraDays }),
  });
  const expiry = row.querySelector(".share-expiry");
  expiry.textContent = share.time_left;
  if (share.expires_at) {
    expiry.title = share.expires_at;
  } else {
    expiry.removeAttribute("title");
    const hadFocus = row.contains(document.activeElement);
    row.querySelector('[data-action="extend"]').remove();
    row.querySelector('[data-action="keep"]').remove();
    if (hadFocus) row.querySelector(".share-title").focus({ preventScroll: true });
  }
  shareStatus(extraDays === null ? "Delningen har nu inget slutdatum." : "Delningen är förlängd.");
}

async function deleteShareRows(rows, trigger) {
  const { deleted } = await apiFetch("/api/shares/delete", {
    method: "POST",
    body: JSON.stringify({ uids: rows.map((row) => row.dataset.uid) }),
  });
  const visible = Array.from(shareGroups.querySelectorAll(".share-group:not([hidden]) tbody tr:not([hidden])"));
  const origin = trigger.closest("tr") || visible.find((row) => row.getBoundingClientRect().bottom > 0);
  const position = Math.max(0, visible.indexOf(origin));
  const removed = new Set(rows);
  const neighbors = [...visible.slice(position), ...visible.slice(0, position).reverse()];
  const next = neighbors.find((row) => !removed.has(row));
  const top = next?.getBoundingClientRect().top;

  for (const row of rows) row.remove();
  filterShares();
  shareStatus(deleted ? `Tog bort ${shareLabel(deleted)}.` : "Delningarna hade redan försvunnit.");
  if (next && !next.hidden) {
    window.scrollBy(0, next.getBoundingClientRect().top - top);
    next.querySelector(".share-title").focus({ preventScroll: true });
  } else {
    const first = shareGroups.querySelector(".share-group:not([hidden]) tbody tr:not([hidden]) .share-title");
    (first || emptyShares).focus({ preventScroll: true });
  }
}

async function applyShareAction(action, rows, trigger, extraDays = null) {
  if (saving) return;
  saving = true;
  try {
    if (action === "delete") {
      await deleteShareRows(rows, trigger);
    } else {
      await changeShareExpiry(rows[0], extraDays);
    }
  } catch (error) {
    if (error instanceof TypeError) {
      shareStatus("Kunde inte nå portalen. Försök igen.");
    } else if (error.message.startsWith("HTTP ")) {
      shareStatus("Portalen kunde inte ändra delningen. Försök igen.");
    } else {
      shareStatus(error.message);
    }
  } finally {
    saving = false;
  }
}

shareSearch.addEventListener("input", () => {
  const url = new URL(location.href);
  if (shareSearch.value) url.searchParams.set("q", shareSearch.value);
  else url.searchParams.delete("q");
  history.replaceState(history.state, "", url);
  for (const group of shareGroups.children) pageLimits.delete(group);
  filterShares();
});
window.addEventListener("pageshow", restoreShareSearch);
shareGroups.addEventListener("change", updateShareSelection);
deleteSelected.addEventListener("click", () => openShareDialog("delete", selectedRows(), deleteSelected));
dismissMessage.addEventListener("click", () => shareStatus(""));

shareGroups.addEventListener("click", (event) => {
  const more = event.target.closest(".share-more");
  if (more) {
    const group = more.closest(".share-group");
    const before = group.querySelectorAll("tbody tr:not([hidden])").length;
    pageLimits.set(group, (pageLimits.get(group) ?? pageSize) + pageSize);
    filterShares();
    const row = group.querySelectorAll("tbody tr:not([hidden])")[before];
    row?.querySelector(".share-title").focus();
    return;
  }
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const rows = [button.closest("tr")];
  const action = button.dataset.action;
  if (action === "keep") {
    applyShareAction(action, rows, button);
  } else {
    openShareDialog(action, rows, button);
  }
});

shareCancel.addEventListener("click", () => shareDialog.close());
shareQuick.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  shareDays.value = button.value;
  shareForm.requestSubmit(shareConfirm);
});
shareForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const { action, rows, trigger } = pendingAction;
  const extraDays = action === "extend" ? shareDays.valueAsNumber : null;
  shareDialog.close();
  applyShareAction(action, rows, trigger, extraDays);
});

restoreShareSearch();
