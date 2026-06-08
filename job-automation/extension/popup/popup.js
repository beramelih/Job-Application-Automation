/**
 * popup.js — the extension UI.
 *
 * Talks to the active tab's content script via chrome.tabs.sendMessage and
 * reads/writes the user profile + settings in chrome.storage.local.
 */
"use strict";

const els = {
  tabUrl: document.getElementById("tab-url"),
  fieldCount: document.getElementById("field-count"),
  matchCount: document.getElementById("match-count"),
  btnPreview: document.getElementById("btn-preview"),
  btnAutofill: document.getElementById("btn-autofill"),
  btnCover: document.getElementById("btn-cover-letter"),
  btnRegen: document.getElementById("btn-regenerate"),
  previewWrap: document.getElementById("preview-wrap"),
  previewBody: document.getElementById("preview-body"),
  form: document.getElementById("profile-form"),
  toast: document.getElementById("toast"),
  statusDot: document.getElementById("status-dot"),
};

let activeTabId = null;

document.addEventListener("DOMContentLoaded", init);

async function init() {
  const tab = await getActiveTab();
  if (!tab) {
    els.tabUrl.textContent = "No active tab";
    disableActions(true);
    return;
  }
  activeTabId = tab.id;
  els.tabUrl.textContent = tab.url || "—";

  await loadProfileIntoForm();
  await refreshCounts();
  await refreshOllamaStatus();

  els.btnPreview.addEventListener("click", onPreview);
  els.btnAutofill.addEventListener("click", onAutofill);
  els.btnCover.addEventListener("click", () => onCoverLetter(false));
  els.btnRegen.addEventListener("click", () => onCoverLetter(true));
  els.form.addEventListener("submit", onSaveProfile);
}

// ----- tab + messaging helpers --------------------------------------------

function getActiveTab() {
  return new Promise((resolve) => {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) =>
      resolve(tabs[0] || null)
    );
  });
}

/** Send a message to the content script; rejects if it isn't reachable. */
function sendToTab(message) {
  return new Promise((resolve, reject) => {
    if (activeTabId == null) {
      reject(new Error("No active tab"));
      return;
    }
    chrome.tabs.sendMessage(activeTabId, message, (resp) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else if (!resp) {
        reject(new Error("No response from page (try reloading the tab)."));
      } else {
        resolve(resp);
      }
    });
  });
}

// ----- counts / status -----------------------------------------------------

async function refreshCounts() {
  try {
    const resp = await sendToTab({ action: "scan" });
    if (resp.ok) {
      els.fieldCount.textContent = resp.fieldCount;
      els.matchCount.textContent = resp.matchedCount;
    }
  } catch (err) {
    els.fieldCount.textContent = "—";
    els.matchCount.textContent = "—";
    // Content script not present on this page (e.g. chrome:// or unsupported).
    disableActions(true);
    showToast(`Not active on this page: ${err.message}`, "error");
  }
}

async function refreshOllamaStatus() {
  const { settings } = await chrome.storage.local.get("settings");
  const cfg = settings || {};
  if (!cfg.ollamaEnabled) {
    setDot("offline", "LLM disabled");
    return;
  }
  try {
    const resp = await fetch(`${cfg.ollamaBaseUrl}/api/tags`, { method: "GET" });
    setDot(resp.ok ? "online" : "offline", resp.ok ? "Ollama online" : "Ollama error");
  } catch {
    setDot("offline", "Ollama unreachable");
  }
}

function setDot(state, title) {
  els.statusDot.className = `dot ${state}`;
  els.statusDot.title = title;
}

function disableActions(disabled) {
  els.btnPreview.disabled = disabled;
  els.btnAutofill.disabled = disabled;
  els.btnCover.disabled = disabled;
}

// ----- preview / autofill --------------------------------------------------

async function onPreview() {
  try {
    const resp = await sendToTab({ action: "preview" });
    if (!resp.ok) throw new Error(resp.error || "Preview failed");
    renderPreview(resp.matches);
  } catch (err) {
    showToast(err.message, "error");
  }
}

function renderPreview(matches) {
  els.previewBody.innerHTML = "";
  if (!matches || matches.length === 0) {
    els.previewWrap.classList.add("hidden");
    showToast("No matching fields found.", "error");
    return;
  }
  for (const m of matches) {
    const tr = document.createElement("tr");
    tr.appendChild(cell(m.label));
    tr.appendChild(cell(m.key));
    tr.appendChild(cell(m.value || "(empty)"));
    els.previewBody.appendChild(tr);
  }
  els.previewWrap.classList.remove("hidden");
}

function cell(text) {
  const td = document.createElement("td");
  td.textContent = text;
  return td;
}

async function onAutofill() {
  try {
    const resp = await sendToTab({ action: "autofill" });
    if (!resp.ok) throw new Error(resp.error || "Autofill failed");
    const { filled, attempted, errors } = resp;
    if (errors && errors.length) {
      showToast(`Filled ${filled}/${attempted}. Issues: ${errors.join("; ")}`, "error");
    } else {
      showToast(`Autofilled ${filled} field${filled === 1 ? "" : "s"}.`, "success");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

// ----- cover letter (Part 3) ----------------------------------------------

async function onCoverLetter(regenerate) {
  els.btnCover.disabled = true;
  els.btnRegen.disabled = true;
  showToast(regenerate ? "Regenerating cover letter…" : "Generating cover letter…", "success");
  try {
    const resp = await sendToTab({ action: "generateCoverLetter", regenerate });
    if (!resp.ok) throw new Error(resp.error || "Generation failed");
    els.btnRegen.classList.remove("hidden");
    showToast("Cover letter inserted.", "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    els.btnCover.disabled = false;
    els.btnRegen.disabled = false;
  }
}

// ----- profile editor ------------------------------------------------------

async function loadProfileIntoForm() {
  const { userProfile, settings } = await chrome.storage.local.get([
    "userProfile",
    "settings",
  ]);
  const data = { ...(userProfile || {}), settings: settings || {} };
  for (const input of els.form.elements) {
    if (!input.name) continue;
    const value = getPath(data, input.name);
    if (input.type === "checkbox") {
      input.checked = Boolean(value);
    } else if (value !== undefined && value !== null) {
      input.value = value;
    }
  }
}

async function onSaveProfile(event) {
  event.preventDefault();
  try {
    const { userProfile, settings } = await chrome.storage.local.get([
      "userProfile",
      "settings",
    ]);
    const profile = userProfile || {};
    const cfg = settings || {};

    for (const input of els.form.elements) {
      if (!input.name) continue;
      const value = input.type === "checkbox" ? input.checked : input.value;
      if (input.name.startsWith("settings.")) {
        setPath({ settings: cfg }, input.name, value);
      } else {
        setPath(profile, input.name, value);
      }
    }

    await chrome.storage.local.set({ userProfile: profile, settings: cfg });
    showToast("Profile saved.", "success");
    await refreshCounts();
    await refreshOllamaStatus();
  } catch (err) {
    showToast(`Save failed: ${err.message}`, "error");
  }
}

/** Read a dot-path ("personal.email") from a nested object. */
function getPath(obj, path) {
  return path.split(".").reduce((acc, k) => (acc == null ? acc : acc[k]), obj);
}

/** Write a dot-path into a nested object, creating intermediate objects. */
function setPath(obj, path, value) {
  const keys = path.split(".");
  let node = obj;
  for (let i = 0; i < keys.length - 1; i++) {
    if (typeof node[keys[i]] !== "object" || node[keys[i]] === null) {
      node[keys[i]] = {};
    }
    node = node[keys[i]];
  }
  node[keys[keys.length - 1]] = value;
}

// ----- toast ---------------------------------------------------------------

let toastTimer = null;
function showToast(message, kind) {
  els.toast.textContent = message;
  els.toast.className = `toast ${kind}`;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 4000);
}
