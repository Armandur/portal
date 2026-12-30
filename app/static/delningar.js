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
const shareDialogItems = document.getElementById("share-dialog-items");
const shareDialogDescription = document.getElementById("share-dialog-description");
const shareConfirm = document.getElementById("share-dialog-confirm");
const shareDays = document.getElementById("share-days");
const shareQuick = document.getElementById("share-quick");
const shareCancel = document.getElementById("share-dialog-cancel");

const pageSize = 25;
const pageLimits = new Map(history.state?.shareLimits ?? []);
const selectedShares = new Set();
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
  return [...selectedShares];
}

function updateShareSelection() {
  const count = selectedRows().length;
  deleteSelected.hidden = count === 0;
  deleteSelected.textContent = `Radera markerade (${count})`;
  updateShareFeedback();
}

function filterShares(returnUid) {
  const terms = shareSearch.value.toLocaleLowerCase("sv").trim().split(/\s+/).filter(Boolean);
  let total = 0;
  let found = 0;
  let shown = 0;
  for (const group of shareGroups.querySelectorAll(".share-group")) {
    const rows = [...group.querySelectorAll("tbody tr")];
    const matches = rows.filter((row) => {
      const title = row.querySelector(".share-title").textContent;
      const filename = row.querySelector(".share-filename").textContent;
      const text = `${title} ${filename} ${group.dataset.project}`.toLocaleLowerCase("sv");
      return terms.every((term) => text.includes(term));
    });
    const key = group.dataset.groupKey;
    const savedLimit = pageLimits.get(key) ?? pageSize;
    const limit = Math.max(savedLimit, matches.findIndex((row) => row.dataset.uid === returnUid) + 1);
    if (limit > savedLimit) pageLimits.set(key, limit);
    const visible = new Set(matches.slice(0, limit));
    for (const row of rows) {
      row.hidden = !visible.has(row);
      if (row.hidden) selectedShares.delete(row);
      row.querySelector("input").checked = selectedShares.has(row);
    }
    group.hidden = matches.length === 0;
    group.querySelector(".share-more").hidden = matches.length <= limit;
    total += rows.length;
    found += matches.length;
    shown += visible.size;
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

function restoreShareView() {
  shareSearch.value = new URL(location.href).searchParams.get("q") || "";
  filterShares(history.state?.shareReturn?.uid);
}

function saveShareView(state = {}, url = location.href) {
  history.replaceState({ ...history.state, ...state, shareLimits: [...pageLimits] }, "", url);
}

function openShareDialog(action, rows, trigger) {
  if (saving || rows.length === 0) return;
  pendingAction = { action, rows, trigger };
  const extending = action === "extend";
  const single = rows.length === 1;
  shareDialogTitle.textContent = extending ? "Förläng delning" : `Radera ${shareLabel(rows.length)}?`;
  shareDialogItem.textContent = single ? rows[0].querySelector(".share-title").textContent : "";
  shareDialogItem.hidden = !single;
  shareDialogItems.hidden = single;
  shareDialogItems.replaceChildren();
  if (!single) {
    for (const row of rows) {
      const item = document.createElement("li");
      item.textContent = row.querySelector(".share-title").textContent;
      shareDialogItems.append(item);
    }
  }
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

  for (const row of rows) {
    selectedShares.delete(row);
    row.remove();
  }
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
  pageLimits.clear();
  saveShareView({ shareReturn: null }, url);
  filterShares();
});
window.addEventListener("pageshow", (event) => {
  selectedShares.clear();
  if (shareDialog.open) shareDialog.close();
  restoreShareView();
  const back = event.persisted || performance.getEntriesByType("navigation")[0]?.type === "back_forward";
  const anchor = back ? history.state?.shareReturn : null;
  requestAnimationFrame(() => {
    // Webbläsaren kan återställa formulär och rullning efter pageshow.
    filterShares();
    if (anchor) {
      const link = shareGroups.querySelector(`[data-uid="${CSS.escape(anchor.uid)}"] .share-title`);
      if (link && !link.closest("tr").hidden) {
        window.scrollBy(0, link.getBoundingClientRect().top - anchor.top);
      }
    }
  });
});
deleteSelected.addEventListener("click", () => openShareDialog("delete", selectedRows(), deleteSelected));
dismissMessage.addEventListener("click", () => shareStatus(""));

shareGroups.addEventListener("click", (event) => {
  const checkbox = event.target.closest('input[type="checkbox"]');
  if (checkbox && event.isTrusted) {
    const row = checkbox.closest("tr");
    if (checkbox.checked) selectedShares.add(row);
    else selectedShares.delete(row);
    updateShareSelection();
    return;
  }
  const link = event.target.closest(".share-title");
  if (link && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
    saveShareView({ shareReturn: { uid: link.closest("tr").dataset.uid, top: link.getBoundingClientRect().top } });
    return;
  }
  const more = event.target.closest(".share-more");
  if (more) {
    const group = more.closest(".share-group");
    const before = group.querySelectorAll("tbody tr:not([hidden])").length;
    const key = group.dataset.groupKey;
    pageLimits.set(key, (pageLimits.get(key) ?? pageSize) + pageSize);
    saveShareView();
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

restoreShareView();
