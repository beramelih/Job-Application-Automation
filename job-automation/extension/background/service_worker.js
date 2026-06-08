/**
 * service_worker.js — MV3 background.
 *
 * Responsibilities:
 *   - On install: initialize a default (empty) user profile + settings in
 *     chrome.storage.local if none exist yet.
 *   - Provide cross-tab / popup messaging helpers (e.g. relay to active tab).
 */
"use strict";

/** The default empty profile, matching data/user_profile_schema.json. */
const DEFAULT_PROFILE = {
  personal: {
    first_name: "",
    last_name: "",
    email: "",
    phone: "",
    address: "",
    city: "",
    state: "",
    zip: "",
    country: "",
    linkedin_url: "",
    github_url: "",
    portfolio_url: "",
  },
  work: {
    current_company: "",
    current_title: "",
    years_experience: "",
    resume_text: "",
  },
  preferences: {
    desired_salary: "",
    work_type: "remote",
    availability: "",
  },
  answers: {
    work_authorization: "Yes",
    sponsorship: "No",
    require_relocation: "No",
    criminal_record: "No",
  },
};

/** Default Ollama settings (Part 3). */
const DEFAULT_SETTINGS = {
  ollamaBaseUrl: "http://localhost:11434",
  ollamaModel: "gemma4:12b",
  ollamaEnabled: true,
};

chrome.runtime.onInstalled.addListener(async () => {
  try {
    const stored = await chrome.storage.local.get(["userProfile", "settings"]);
    const toSet = {};
    if (!stored.userProfile) toSet.userProfile = DEFAULT_PROFILE;
    if (!stored.settings) toSet.settings = DEFAULT_SETTINGS;
    if (Object.keys(toSet).length > 0) {
      await chrome.storage.local.set(toSet);
      console.log("[sw] Initialized defaults:", Object.keys(toSet));
    }
  } catch (err) {
    console.error("[sw] onInstalled init failed:", err);
  }
});

/**
 * Relay messages if the popup ever needs the worker to forward something to
 * the active tab's content script. Returns true to keep the channel open for
 * the async sendResponse.
 */
async function getOllamaSettings() {
  const { settings } = await chrome.storage.local.get("settings");
  const s = settings || {};
  return {
    baseUrl: s.ollamaBaseUrl || "http://localhost:11434",
    model: s.ollamaModel || "gemma4:12b",
    enabled: s.ollamaEnabled !== false,
  };
}

/**
 * Ollama calls are proxied through the service worker because content scripts
 * run in the page origin and would be blocked by CORS. The worker runs in the
 * extension origin, which (with host_permissions for localhost:11434) is exempt.
 */
async function ollamaGenerate({ prompt, system, timeoutMs }) {
  const settings = await getOllamaSettings();
  if (!settings.enabled) throw new Error("LLM assistance is disabled in settings.");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs || 120000);
  try {
    const body = { model: settings.model, prompt, stream: false };
    if (system) body.system = system;
    const resp = await fetch(`${settings.baseUrl}/api/generate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!resp.ok) throw new Error(`Ollama HTTP ${resp.status}`);
    const data = await resp.json();
    return (data.response || "").trim();
  } finally {
    clearTimeout(timer);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message) return false;

  // Ollama proxy used by content scripts (Part 3).
  if (message.action === "ollamaGenerate") {
    ollamaGenerate(message)
      .then((text) => sendResponse({ ok: true, text }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true; // async
  }

  if (message.target !== "background") return false;

  if (message.action === "relayToActiveTab") {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      const tab = tabs[0];
      if (!tab || tab.id === undefined) {
        sendResponse({ ok: false, error: "No active tab." });
        return;
      }
      chrome.tabs.sendMessage(tab.id, message.payload, (resp) => {
        if (chrome.runtime.lastError) {
          sendResponse({ ok: false, error: chrome.runtime.lastError.message });
        } else {
          sendResponse({ ok: true, response: resp });
        }
      });
    });
    return true; // async
  }
  return false;
});
