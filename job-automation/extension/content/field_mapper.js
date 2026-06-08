/**
 * field_mapper.js — core intelligence for matching and filling form fields.
 *
 * Loaded as a plain content script (no ES modules), so everything is exposed
 * on a single global: `window.FieldMapper`.
 *
 * Responsibilities:
 *   - fieldMap:           intent -> array of regex patterns
 *   - mapField(el):       returns a profile key (string) or null
 *   - resolveValue(p,k):  turns a profile object + key into a string value
 *   - fillField(el,val):  fills input/textarea/select + checkbox/radio,
 *                         dispatching React/Angular-friendly events
 *
 * The LLM fallback (Part 3) is attached later in this file under
 * FieldMapper.llm.* and is used by content.js when mapField() returns null.
 */
(function () {
  "use strict";

  /**
   * Map of profile-key -> ordered list of regex patterns. The first intent
   * whose patterns match an element's identifying text wins. Order matters:
   * more specific keys (first_name) must come before generic ones (name).
   */
  const fieldMap = {
    first_name: [/first[\s_-]*name/i, /given[\s_-]*name/i, /\bfname\b/i, /forename/i],
    last_name: [/last[\s_-]*name/i, /family[\s_-]*name/i, /\blname\b/i, /surname/i],
    full_name: [/full[\s_-]*name/i, /^name$/i, /your[\s_-]*name/i, /candidate[\s_-]*name/i],
    email: [/e[-\s]?mail/i, /electronic[\s_-]*mail/i],
    phone: [/phone/i, /mobile/i, /telephone/i, /\btel\b/i, /contact[\s_-]*number/i],
    address: [/street/i, /address(?![\s_-]*(2|line\s*2))/i, /addr(?!ess[\s_-]*2)/i],
    city: [/city/i, /town/i, /locality/i],
    state: [/\bstate\b/i, /province/i, /region/i],
    zip: [/zip/i, /postal[\s_-]*code/i, /post[\s_-]*code/i, /\bzipcode\b/i],
    country: [/country/i, /nation/i],
    linkedin: [/linked[\s_-]?in/i, /linkedin[\s_-]*(url|profile)/i],
    github: [/git[\s_-]?hub/i, /github[\s_-]*(url|profile)/i],
    portfolio: [/portfolio/i, /personal[\s_-]*(site|website)/i, /\bwebsite\b/i],
    current_company: [/current[\s_-]*(company|employer)/i, /\bemployer\b/i, /company[\s_-]*name/i],
    current_title: [/current[\s_-]*(title|role|position)/i, /job[\s_-]*title/i, /your[\s_-]*title/i],
    years_experience: [/years[\s_-]*(of[\s_-]*)?experience/i, /experience[\s_-]*years/i, /\byoe\b/i],
    salary: [/salary/i, /compensation/i, /desired[\s_-]*pay/i, /expected[\s_-]*pay/i],
    cover_letter: [/cover[\s_-]*letter/i, /motivation/i, /why[\s_-]*do[\s_-]*you/i, /tell[\s_-]*us[\s_-]*about/i],
    resume_text: [/resume/i, /\bcv\b/i, /curriculum[\s_-]*vitae/i, /paste[\s_-]*resume/i],
    work_authorization: [
      /authoriz/i,
      /authoris/i,
      /legally[\s_-]*(allowed|able)[\s_-]*to[\s_-]*work/i,
      /right[\s_-]*to[\s_-]*work/i,
      /work[\s_-]*permit/i,
    ],
    sponsorship: [/sponsor/i, /visa[\s_-]*sponsor/i, /require[\s_-]*sponsorship/i],
  };

  /**
   * Resolve a profile key into a string value from the stored profile object.
   * The profile is the nested object validated by user_profile_schema.json.
   * Returns "" when the key has no stored value.
   */
  function resolveValue(profile, key) {
    if (!profile) return "";
    const personal = profile.personal || {};
    const work = profile.work || {};
    const prefs = profile.preferences || {};
    const answers = profile.answers || {};

    switch (key) {
      case "first_name":
        return personal.first_name || "";
      case "last_name":
        return personal.last_name || "";
      case "full_name":
        return [personal.first_name, personal.last_name].filter(Boolean).join(" ");
      case "email":
        return personal.email || "";
      case "phone":
        return personal.phone || "";
      case "address":
        return personal.address || "";
      case "city":
        return personal.city || "";
      case "state":
        return personal.state || "";
      case "zip":
        return personal.zip || "";
      case "country":
        return personal.country || "";
      case "linkedin":
        return personal.linkedin_url || "";
      case "github":
        return personal.github_url || "";
      case "portfolio":
        return personal.portfolio_url || "";
      case "current_company":
        return work.current_company || "";
      case "current_title":
        return work.current_title || "";
      case "years_experience":
        return work.years_experience || "";
      case "resume_text":
        return work.resume_text || "";
      case "salary":
        return prefs.desired_salary || "";
      case "work_authorization":
        return answers.work_authorization || "";
      case "sponsorship":
        return answers.sponsorship || "";
      case "cover_letter":
        // Generated on demand by content.js; nothing stored.
        return "";
      default:
        return "";
    }
  }

  /** All known profile keys (used for previews and the LLM prompt options). */
  const PROFILE_KEYS = Object.keys(fieldMap);

  /**
   * Collect the human-readable text that identifies an input element:
   * its name, id, placeholder, aria-label, and associated <label> text.
   */
  function getFieldSignals(el) {
    const signals = [];
    const push = (v) => {
      if (v && typeof v === "string") signals.push(v);
    };
    push(el.getAttribute("name"));
    push(el.getAttribute("id"));
    push(el.getAttribute("placeholder"));
    push(el.getAttribute("aria-label"));
    push(el.getAttribute("autocomplete"));
    push(el.getAttribute("data-automation-id")); // Workday
    push(getLabelText(el));
    return signals;
  }

  /** Find the visible label text associated with an input element. */
  function getLabelText(el) {
    // 1) <label for="id">
    if (el.id) {
      const byFor = document.querySelector(`label[for="${cssEscape(el.id)}"]`);
      if (byFor) return byFor.textContent.trim();
    }
    // 2) Wrapping <label>
    const wrapping = el.closest("label");
    if (wrapping) return wrapping.textContent.trim();
    // 3) aria-labelledby
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const ref = document.getElementById(labelledBy);
      if (ref) return ref.textContent.trim();
    }
    // 4) Nearest preceding label-ish element within the same field group.
    const group = el.closest("div, fieldset, section, li");
    if (group) {
      const candidate = group.querySelector("label, legend, .label");
      if (candidate) return candidate.textContent.trim();
    }
    return "";
  }

  /** Minimal CSS.escape fallback for older engines. */
  function cssEscape(value) {
    if (window.CSS && typeof window.CSS.escape === "function") {
      return window.CSS.escape(value);
    }
    return String(value).replace(/[^a-zA-Z0-9_-]/g, "\\$&");
  }

  /**
   * mapField(inputElement) -> profileKey | null
   * Regex-only matching against the element's identifying signals.
   */
  function mapField(el) {
    if (!el) return null;
    const signals = getFieldSignals(el);
    if (signals.length === 0) return null;

    for (const key of PROFILE_KEYS) {
      const patterns = fieldMap[key];
      for (const signal of signals) {
        for (const re of patterns) {
          if (re.test(signal)) {
            return key;
          }
        }
      }
    }
    return null;
  }

  // ----- value setting helpers (React/Angular friendly) --------------------

  /**
   * Set a value on an input/textarea using the native setter so that React's
   * value tracker notices the change, then dispatch input + change events.
   */
  function setNativeValue(el, value) {
    const proto =
      el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : HTMLInputElement.prototype;
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
    if (descriptor && descriptor.set) {
      descriptor.set.call(el, value);
    } else {
      el.value = value;
    }
  }

  /** Dispatch the events frameworks listen for (React, Angular, Vue). */
  function dispatchInputEvents(el) {
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    // Angular/Material often also listen for blur to run validation.
    el.dispatchEvent(new Event("blur", { bubbles: true }));
  }

  /** Interpret a yes/no-ish value as a boolean (for checkbox/radio). */
  function isAffirmative(value) {
    return /^(yes|true|y|1|on)$/i.test(String(value).trim());
  }

  /**
   * fillField(inputElement, value) -> boolean (whether it filled something)
   * Handles text inputs, textareas, selects, checkboxes and radio buttons.
   */
  function fillField(el, value) {
    if (!el || value === undefined || value === null || value === "") return false;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();

    try {
      if (tag === "select") {
        return fillSelect(el, value);
      }
      if (type === "checkbox") {
        const shouldCheck = isAffirmative(value);
        if (el.checked !== shouldCheck) {
          el.checked = shouldCheck;
          dispatchInputEvents(el);
        }
        return true;
      }
      if (type === "radio") {
        return fillRadioGroup(el, value);
      }
      // Default: text-like input or textarea.
      setNativeValue(el, String(value));
      dispatchInputEvents(el);
      return true;
    } catch (err) {
      console.error("[FieldMapper] fillField failed:", err);
      return false;
    }
  }

  /** Select the <option> that best matches the desired value. */
  function fillSelect(selectEl, value) {
    const target = String(value).trim().toLowerCase();
    const options = Array.from(selectEl.options);
    let match = options.find((o) => o.value.trim().toLowerCase() === target);
    if (!match) {
      match = options.find((o) => o.textContent.trim().toLowerCase() === target);
    }
    if (!match) {
      // Loose contains match (e.g. "United States" vs "United States of America").
      match = options.find(
        (o) =>
          o.textContent.trim().toLowerCase().includes(target) ||
          (target && target.includes(o.textContent.trim().toLowerCase()))
      );
    }
    if (match) {
      selectEl.value = match.value;
      dispatchInputEvents(selectEl);
      return true;
    }
    return false;
  }

  /**
   * For a radio group, find the radio (sharing this element's name) whose
   * value/label matches the desired yes/no answer and select it.
   */
  function fillRadioGroup(radioEl, value) {
    const name = radioEl.getAttribute("name");
    const group = name
      ? Array.from(document.querySelectorAll(`input[type="radio"][name="${cssEscape(name)}"]`))
      : [radioEl];
    const wantYes = isAffirmative(value);
    const wantText = String(value).trim().toLowerCase();

    for (const radio of group) {
      const label = getLabelText(radio).toLowerCase();
      const rv = (radio.value || "").toLowerCase();
      const matchesText = rv === wantText || label === wantText;
      const matchesYesNo =
        (wantYes && (/^(yes|true)$/i.test(rv) || /\byes\b/.test(label))) ||
        (!wantYes && (/^(no|false)$/i.test(rv) || /\bno\b/.test(label)));
      if (matchesText || matchesYesNo) {
        radio.checked = true;
        dispatchInputEvents(radio);
        return true;
      }
    }
    return false;
  }

  // Expose the public API on a single global.
  window.FieldMapper = {
    fieldMap,
    PROFILE_KEYS,
    mapField,
    resolveValue,
    fillField,
    getFieldSignals,
    getLabelText,
    // FieldMapper.llm.* is attached by the LLM-fallback block (Part 3) below.
    llm: null,
  };
})();

/**
 * Part 3 — Local LLM fallback (Ollama).
 *
 * When mapField() returns null, we ask the local model which profile key a
 * field label most likely refers to. Responses are cached in
 * chrome.storage.local (key: "llmFieldCache") to avoid repeated calls for the
 * same label. Everything degrades gracefully: if the LLM is disabled or
 * unreachable, classification simply returns null and regex matches stand.
 */
(function () {
  "use strict";

  const FM = window.FieldMapper;
  if (!FM) return;

  const CACHE_KEY = "llmFieldCache";

  /** Read Ollama settings from storage (set by the popup / service worker). */
  function getSettings() {
    return new Promise((resolve) => {
      chrome.storage.local.get("settings", (res) => {
        const s = res.settings || {};
        resolve({
          baseUrl: s.ollamaBaseUrl || "http://localhost:11434",
          model: s.ollamaModel || "gemma4:12b",
          enabled: s.ollamaEnabled !== false,
        });
      });
    });
  }

  function getCache() {
    return new Promise((resolve) => {
      chrome.storage.local.get(CACHE_KEY, (res) => resolve(res[CACHE_KEY] || {}));
    });
  }

  function setCacheEntry(label, value) {
    return new Promise((resolve) => {
      chrome.storage.local.get(CACHE_KEY, (res) => {
        const cache = res[CACHE_KEY] || {};
        cache[label] = value;
        chrome.storage.local.set({ [CACHE_KEY]: cache }, resolve);
      });
    });
  }

  /**
   * Low-level call to Ollama's /api/generate, PROXIED through the service
   * worker (content-script fetch to localhost would be blocked by CORS).
   * Throws on disabled/unreachable so callers can fall back.
   */
  function generate(prompt, { system = null, timeoutMs = 120000 } = {}) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage(
        { action: "ollamaGenerate", prompt, system, timeoutMs },
        (resp) => {
          if (chrome.runtime.lastError) {
            reject(new Error(chrome.runtime.lastError.message));
          } else if (!resp || !resp.ok) {
            reject(new Error((resp && resp.error) || "Ollama call failed"));
          } else {
            resolve((resp.text || "").trim());
          }
        }
      );
    });
  }

  /**
   * Ask the model which profile key a label refers to.
   * Returns a valid profile key, or null for "unknown"/errors.
   */
  async function classifyField(label) {
    const clean = (label || "").trim();
    if (!clean) return null;

    const cache = await getCache();
    if (Object.prototype.hasOwnProperty.call(cache, clean)) {
      const cached = cache[clean];
      return cached === "unknown" ? null : cached;
    }

    const options = FM.PROFILE_KEYS.join(", ");
    const prompt =
      `Given this form field label: '${clean}', which of these profile ` +
      `fields does it most likely refer to? Options: ${options}. ` +
      `Reply with only the matching key or 'unknown'.`;

    let answer = "unknown";
    try {
      const raw = await generate(prompt, {
        system: "You map form labels to profile field keys. Reply with exactly one token.",
      });
      const token = raw.toLowerCase().replace(/[^a-z_]/g, "");
      answer = FM.PROFILE_KEYS.includes(token) ? token : "unknown";
    } catch (err) {
      // Unreachable/disabled: don't cache failures, just fall back to null.
      console.warn("[FieldMapper.llm] classify failed:", err.message);
      return null;
    }

    await setCacheEntry(clean, answer);
    return answer === "unknown" ? null : answer;
  }

  /**
   * Classify a batch of unmatched elements. Runs sequentially to respect the
   * single local model. Returns [{element, key}] for confident matches only.
   */
  async function classifyUnmatched(elements) {
    const settings = await getSettings();
    if (!settings.enabled || !elements || elements.length === 0) return [];

    const out = [];
    for (const el of elements) {
      const label = FM.getLabelText(el) || el.getAttribute("name") || "";
      const key = await classifyField(label);
      if (key) out.push({ element: el, key });
    }
    return out;
  }

  FM.llm = { getSettings, generate, classifyField, classifyUnmatched };
})();
