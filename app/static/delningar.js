const shareGroups = document.getElementById("share-groups");
const shareSearch = document.getElementById("shares-search");
const shareCount = document.getElementById("shares-count");
const shareMessage = document.getElementById("shares-message");
const emptyShares = document.getElementById("shares-empty");
const deleteSelected = document.getElementById("shares-delete-selected");
const shareDialog = document.getElementById("share-dialog");
const shareForm = document.getElementById("share-dialog-form");
const shareDialogTitle = document.getElementById("share-dialog-title");
const shareDialogDescription = document.getElementById("share-dialog-description");
const shareConfirm = document.getElementById("share-dialog-confirm");
const shareDays = document.getElementById("share-days");
const shareCancel = document.getElementById("share-dialog-cancel");

let pendingAction;
let saving = false;

function shareLabel(count) {
  return `${count} ${count === 1 ? "delning" : "delningar"}`;
}

function shareStatus(message) {
  shareMessage.hidden = false;
  shareMessage.textContent = message;
}

function selectedRows() {
  return Array.from(shareGroups.querySelectorAll("input:checked"), (box) => box.closest("tr"));
}

function updateShareSelection() {
  const count = selectedRows().length;
  deleteSelected.disabled = count === 0;
  deleteSelected.textContent = count ? `Radera markerade (${count})` : "Radera markerade";
}

function filterShares() {
  const terms = shareSearch.value.toLocaleLowerCase("sv").trim().split(/\s+/).filter(Boolean);
  let total = 0;
  let visible = 0;
  for (const group of shareGroups.querySelectorAll(".share-group")) {
    let matches = 0;
    for (const row of group.querySelectorAll("tbody tr")) {
      const title = row.querySelector(".share-title").textContent;
      const filename = row.querySelector(".share-filename").textContent;
      const text = `${title} ${filename} ${group.dataset.project}`.toLocaleLowerCase("sv");
      row.hidden = !terms.every((term) => text.includes(term));
      if (row.hidden) {
        row.querySelector("input").checked = false;
      } else {
        matches += 1;
      }
      total += 1;
    }
    group.hidden = matches === 0;
    visible += matches;
  }
  shareCount.textContent = terms.length ? `${visible} av ${shareLabel(total)}` : shareLabel(total);
  emptyShares.textContent = total ? "Inga delningar matchar sökningen." : "Det finns inga aktiva delningar.";
  emptyShares.hidden = visible !== 0;
  updateShareSelection();
}

function openShareDialog(action, rows) {
  if (saving) return;
  pendingAction = { action, rows };
  const extending = action === "extend";
  const count = shareLabel(rows.length);
  shareDialogTitle.textContent = extending ? "Förläng delning" : `Radera ${count}?`;
  shareDialogDescription.textContent = extending
    ? rows[0].querySelector(".share-title").textContent
    : rows.length === 1
      ? "Delningslänken slutar fungera direkt."
      : "Delningslänkarna slutar fungera direkt.";
  shareConfirm.textContent = extending ? "Förläng" : "Radera";
  shareDays.disabled = !extending;
  shareDays.closest("label").hidden = !extending;
  shareDays.value = "1";
  shareDialog.showModal();
  (extending ? shareDays : shareCancel).focus();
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
    if (hadFocus) row.querySelector(".share-title").focus();
  }
  shareStatus(extraDays === null ? "Delningen har nu inget slutdatum." : "Delningen är förlängd.");
}

async function deleteShareRows(rows) {
  const { deleted } = await apiFetch("/api/shares/delete", {
    method: "POST",
    body: JSON.stringify({ uids: rows.map((row) => row.dataset.uid) }),
  });
  for (const row of rows) row.remove();
  filterShares();
  shareStatus(deleted ? `Tog bort ${shareLabel(deleted)}.` : "Delningarna hade redan försvunnit.");
  shareSearch.focus();
}

async function applyShareAction(action, rows, extraDays = null) {
  if (saving) return;
  saving = true;
  try {
    if (action === "delete") {
      await deleteShareRows(rows);
    } else {
      await changeShareExpiry(rows[0], extraDays);
    }
  } catch (error) {
    shareStatus(error.message);
  } finally {
    saving = false;
  }
}

shareSearch.addEventListener("input", filterShares);
shareGroups.addEventListener("change", updateShareSelection);
deleteSelected.addEventListener("click", () => openShareDialog("delete", selectedRows()));

shareGroups.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const rows = [button.closest("tr")];
  const action = button.dataset.action;
  if (action === "keep") {
    applyShareAction(action, rows);
  } else {
    openShareDialog(action, rows);
  }
});

shareCancel.addEventListener("click", () => shareDialog.close());
shareForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const { action, rows } = pendingAction;
  const extraDays = action === "extend" ? shareDays.valueAsNumber : null;
  shareDialog.close();
  applyShareAction(action, rows, extraDays);
});

filterShares();
