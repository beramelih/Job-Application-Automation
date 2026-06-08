# Part 2 — Chrome Extension (Autofill)

A Manifest V3 extension that detects job-application form fields on supported
ATS sites and autofills them from a stored profile. Vanilla JS, no frameworks.
Part 3 adds local-LLM assistance (ambiguous fields + cover letters) via Ollama.

## Load the extension

1. Open `chrome://extensions`.
2. Toggle **Developer mode** (top-right).
3. Click **Load unpacked** and select this `extension/` folder.
4. Pin the extension and open any supported job application page.

## Supported sites (host permissions)

`*.greenhouse.io`, `*.lever.co`, `*.workday.com`, `*.myworkdayjobs.com`,
`*.taleo.net`, `*.jobvite.com`, `linkedin.com`, `indeed.com`.

## Usage

1. Open the popup and expand **Edit Profile** to enter your details (saved to
   `chrome.storage.local`). Set your Ollama base URL/model under **Local LLM**.
2. On an application page, matched fields get a subtle green outline.
3. Click **Preview matches** to see the field → value table before filling.
4. Click **Autofill** to fill all matched fields. Nothing is filled
   automatically — it always requires this explicit click.
5. On pages with a cover-letter/motivation box, click **Generate cover letter**
   (and **Regenerate** to try again). Requires Ollama running (Part 3).

## Files

| File | Purpose |
|------|---------|
| `manifest.json` | MV3 manifest, permissions, content-script registration |
| `data/user_profile_schema.json` | JSON schema for the stored profile |
| `content/field_mapper.js` | regex field map, `mapField`, `fillField`, LLM fallback |
| `content/content.js` | scan + MutationObserver, highlight, message handlers |
| `popup/popup.html` `.css` `.js` | UI: counts, preview, autofill, profile editor |
| `background/service_worker.js` | install defaults, cross-tab messaging |

## How filling works on React/Angular forms

`fillField()` sets values via the native `value` setter and dispatches
`input` + `change` (+ `blur`) events, so controlled components on Greenhouse,
Lever, and Workday register the change instead of silently reverting.

## Notes

- The extension never submits forms; it only fills fields you can review first.
- If the popup shows "Not active on this page", the current tab isn't a
  supported host (or needs a reload after install).
