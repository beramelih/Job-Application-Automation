/**
 * content.js — runs in the page, detects application form fields, matches them
 * to profile keys via FieldMapper, highlights matches, and fills on demand.
 *
 * Design rules (per spec):
 *   - NEVER autofill automatically. Filling only happens on an explicit
 *     {action:"autofill"} message from the popup.
 *   - Re-scan on DOM mutations (SPA forms like Workday/Greenhouse load late).
 *   - Highlight matched fields with a subtle, non-intrusive green outline.
 *
 * Messages handled (from popup / service worker):
 *   {action:"scan"}      -> {fieldCount, matchedCount, url}
 *   {action:"preview"}   -> {matches:[{key, label, value, selector}]}
 *   {action:"autofill"}  -> {filled, attempted, errors:[...]}
 *   {action:"generateCoverLetter"} (Part 3, added later)
 */
(function () {
  "use strict";

  const FM = window.FieldMapper;
  if (!FM) {
    console.error("[content] FieldMapper not loaded; aborting.");
    return;
  }

  const HIGHLIGHT_CLASS = "jaf-matched-field";
  const HIGHLIGHT_STYLE_ID = "jaf-highlight-style";

  /** Live list of {element, key} for currently matched fields. */
  let matches = [];
  /** Cached user profile (loaded from storage, refreshed before fills). */
  let cachedProfile = null;

  injectHighlightStyles();
  loadProfile().then(scheduleScan);
  observeMutations();
  registerMessageHandlers();

  // ----- profile ----------------------------------------------------------

  function loadProfile() {
    return new Promise((resolve) => {
      chrome.storage.local.get("userProfile", (res) => {
        if (chrome.runtime.lastError) {
          console.error("[content] storage error:", chrome.runtime.lastError);
          cachedProfile = null;
        } else {
          cachedProfile = res.userProfile || null;
        }
        resolve(cachedProfile);
      });
    });
  }

  // ----- scanning ----------------------------------------------------------

  /** Return all visible, fillable form fields on the page. */
  function getCandidateFields() {
    const nodes = Array.from(
      document.querySelectorAll("input, textarea, select")
    );
    return nodes.filter(isFillable);
  }

  function isFillable(el) {
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (["hidden", "submit", "button", "reset", "image", "file"].includes(type)) {
      return false;
    }
    if (el.disabled || el.readOnly) return false;
    // Visibility check.
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    if (rect.width === 0 && rect.height === 0) return false;
    return true;
  }

  /**
   * Scan the page: regex-map each field, highlight matches, store them.
   * Unmatched fields are passed to the (optional) LLM fallback in Part 3.
   */
  async function scanForm() {
    const fields = getCandidateFields();
    const found = [];
    const unmatched = [];

    for (const el of fields) {
      const key = FM.mapField(el);
      if (key) {
        found.push({ element: el, key });
      } else {
        unmatched.push(el);
      }
    }

    // Part 3 hook: ask the local LLM about fields regex couldn't classify.
    if (FM.llm && typeof FM.llm.classifyUnmatched === "function") {
      try {
        const llmMatches = await FM.llm.classifyUnmatched(unmatched);
        for (const m of llmMatches) found.push(m);
      } catch (err) {
        console.warn("[content] LLM classify skipped:", err);
      }
    }

    matches = found;
    refreshHighlights();
    return matches;
  }

  // Debounce rapid scans triggered by mutation bursts.
  let scanTimer = null;
  function scheduleScan() {
    if (scanTimer) clearTimeout(scanTimer);
    scanTimer = setTimeout(() => {
      scanForm().catch((err) => console.error("[content] scan failed:", err));
    }, 300);
  }

  function observeMutations() {
    const observer = new MutationObserver((mutations) => {
      const structural = mutations.some(
        (m) => m.addedNodes.length > 0 || m.removedNodes.length > 0
      );
      if (structural) scheduleScan();
    });
    observer.observe(document.documentElement, {
      childList: true,
      subtree: true,
    });
  }

  // ----- highlighting ------------------------------------------------------

  function injectHighlightStyles() {
    if (document.getElementById(HIGHLIGHT_STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = HIGHLIGHT_STYLE_ID;
    style.textContent = `
      .${HIGHLIGHT_CLASS} {
        outline: 2px solid rgba(34, 197, 94, 0.55) !important;
        outline-offset: 1px !important;
        border-radius: 3px;
        transition: outline-color 0.2s ease-in-out;
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function refreshHighlights() {
    // Clear stale highlights.
    document
      .querySelectorAll("." + HIGHLIGHT_CLASS)
      .forEach((el) => el.classList.remove(HIGHLIGHT_CLASS));
    // Apply to current matches.
    for (const { element } of matches) {
      element.classList.add(HIGHLIGHT_CLASS);
    }
  }

  // ----- filling -----------------------------------------------------------

  async function autofillAll() {
    await loadProfile();
    if (!cachedProfile) {
      return { filled: 0, attempted: 0, errors: ["No profile saved. Open the popup and add your profile."] };
    }

    let filled = 0;
    let attempted = 0;
    const errors = [];

    for (const { element, key } of matches) {
      const value = FM.resolveValue(cachedProfile, key);
      if (!value) continue; // nothing stored for this key
      attempted += 1;
      try {
        const ok = FM.fillField(element, value);
        if (ok) filled += 1;
        else errors.push(`Could not fill "${key}"`);
      } catch (err) {
        errors.push(`${key}: ${err.message}`);
      }
    }
    return { filled, attempted, errors };
  }

  /** Build a serializable preview of matched fields for the popup table. */
  function buildPreview() {
    const profile = cachedProfile;
    return matches.map(({ element, key }) => ({
      key,
      label: FM.getLabelText(element) || element.getAttribute("name") || element.id || "(field)",
      value: profile ? FM.resolveValue(profile, key) : "",
      tag: element.tagName.toLowerCase(),
    }));
  }

  // ----- messaging ---------------------------------------------------------

  function registerMessageHandlers() {
    chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
      if (!message || !message.action) return false;

      switch (message.action) {
        case "scan":
          scanForm()
            .then(() =>
              sendResponse({
                ok: true,
                fieldCount: getCandidateFields().length,
                matchedCount: matches.length,
                url: location.href,
              })
            )
            .catch((err) => sendResponse({ ok: false, error: err.message }));
          return true; // async

        case "preview":
          loadProfile()
            .then(() => sendResponse({ ok: true, matches: buildPreview() }))
            .catch((err) => sendResponse({ ok: false, error: err.message }));
          return true;

        case "autofill":
          autofillAll()
            .then((result) => sendResponse({ ok: true, ...result }))
            .catch((err) => sendResponse({ ok: false, error: err.message }));
          return true;

        // Part 3 — handled by the cover-letter module attached below.
        case "generateCoverLetter":
          if (window.__jafCoverLetter) {
            window
              .__jafCoverLetter(message)
              .then((r) => sendResponse(r))
              .catch((err) => sendResponse({ ok: false, error: err.message }));
            return true;
          }
          sendResponse({ ok: false, error: "Cover letter module not available." });
          return false;

        default:
          return false;
      }
    });
  }

  // ----- cover letter generator (Part 3) -----------------------------------

  /** Find a cover-letter / motivation field on the page (textarea preferred). */
  function findCoverLetterField() {
    const matched = matches.find((m) => m.key === "cover_letter");
    if (matched) return matched.element;
    // Fall back to scanning textareas directly.
    const textareas = Array.from(document.querySelectorAll("textarea")).filter(
      isFillable
    );
    return textareas.find((t) => FM.mapField(t) === "cover_letter") || null;
  }

  /** Heuristically scrape the job title and description from the page DOM. */
  function scrapeJobContext() {
    const title =
      (document.querySelector("h1") && document.querySelector("h1").textContent.trim()) ||
      document.title ||
      "this role";

    // Prefer obvious description containers, else the largest text block.
    const selectors = [
      "#content",
      ".job-description",
      '[class*="description"]',
      '[data-testid*="description"]',
      "main",
      "article",
    ];
    let description = "";
    for (const sel of selectors) {
      const node = document.querySelector(sel);
      if (node && node.textContent.trim().length > description.length) {
        description = node.textContent.trim();
      }
    }
    if (!description) description = document.body.innerText.slice(0, 4000);
    return { title, description: description.slice(0, 6000) };
  }

  /**
   * Generate a tailored cover letter via the local LLM and insert it into the
   * detected field. Returns {ok, text} or {ok:false, error}.
   */
  async function generateCoverLetter() {
    if (!FM.llm) {
      return { ok: false, error: "LLM module not loaded." };
    }
    const field = findCoverLetterField();
    if (!field) {
      return { ok: false, error: "No cover letter / motivation field found on this page." };
    }
    await loadProfile();
    const resume = cachedProfile && FM.resolveValue(cachedProfile, "resume_text");
    if (!resume) {
      return { ok: false, error: "Add your resume text in the profile first." };
    }

    const { title, description } = scrapeJobContext();
    const prompt =
      `Write a concise, professional 3-paragraph cover letter tailored to this job. ` +
      `Use first person. Do not use placeholders or bracketed text.\n\n` +
      `My background (resume):\n"""${resume}"""\n\n` +
      `Job title: ${title}\n\n` +
      `Job description:\n"""${description}"""`;

    try {
      const text = await FM.llm.generate(prompt, {
        system: "You are an expert career writer producing ready-to-send cover letters.",
        timeoutMs: 300000,
      });
      if (!text) return { ok: false, error: "Empty response from model." };
      FM.fillField(field, text);
      return { ok: true, text };
    } catch (err) {
      return { ok: false, error: `Generation failed: ${err.message}` };
    }
  }

  // Exposed so the message handler ({action:"generateCoverLetter"}) can call it.
  window.__jafCoverLetter = generateCoverLetter;

  // Expose a tiny hook so the Part 3 module can access scan state.
  window.__jafContent = {
    getMatches: () => matches,
    rescan: scanForm,
    getProfile: () => cachedProfile,
  };
})();
