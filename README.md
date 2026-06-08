# Job Application Automation System

A three-part system for finding jobs and applying faster, with a **local** LLM
(no cloud APIs). Each part runs independently; Part 3 (Ollama) is shared.

```
job-automation/
├── scraper/        # Part 1 — Python async job scraper (+ Part 3 analyzer)
├── extension/      # Part 2 — MV3 Chrome autofill extension (+ Part 3 LLM)
└── README.md       # this file
```

| Part | What it does | Where |
|------|--------------|-------|
| 1 | Scrapes Greenhouse/Lever (APIs) + Indeed/LinkedIn (Playwright) into SQLite | [`scraper/`](scraper/) |
| 2 | Detects + autofills application forms from your stored profile | [`extension/`](extension/) |
| 3 | Local LLM (Ollama/Gemma 4) for ambiguous fields, cover letters, job analysis | shared |

## Prerequisites

- Python 3.11+
- Google Chrome
- [Ollama](https://ollama.com) (>= 0.6, for the `gemma4` tag) for Part 3

## 0. Set up the local LLM (Part 3)

```bash
# Install Ollama (macOS); see ollama.com for other platforms.
brew install ollama

# Start the server (leave running).
ollama serve

# Pull the model (~8 GB; needs ~16 GB RAM / 8 GB VRAM).
ollama pull gemma4:12b

# Sanity check.
curl http://localhost:11434/api/tags
```

Everything degrades gracefully if Ollama is off: the scraper stores jobs without
analysis (retried next run), and the extension keeps its regex field matches.

## 1. Run the scraper

```bash
cd scraper
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium     # only for Indeed/LinkedIn
# Edit config.yaml: set your company slugs and toggle sources.
python main.py
```

Output lands in `scraper/jobs.db`. See [`scraper/README.md`](scraper/README.md).

## 2. Load the Chrome extension

1. `chrome://extensions` → enable **Developer mode**.
2. **Load unpacked** → select the `extension/` folder.
3. Open the popup → **Edit Profile** → fill in your details and Ollama settings.
4. On a supported application page: matched fields turn green; click **Preview
   matches**, then **Autofill**. Use **Generate cover letter** where applicable.

See [`extension/README.md`](extension/README.md).

## How the three parts connect

```mermaid
flowchart LR
  subgraph P1[Part 1: Scraper]
    A[Greenhouse/Lever APIs] --> DB[(SQLite jobs.db)]
    B[Indeed/LinkedIn Playwright] --> DB
    DB --> AN[JobAnalyzer]
  end
  subgraph P3[Part 3: Ollama / Gemma 4]
    OL[localhost:11434]
  end
  subgraph P2[Part 2: Extension]
    CS[content.js + field_mapper.js]
    PUP[popup]
  end
  AN -->|extract skills, seniority, salary| OL
  CS -->|classify unknown fields + cover letters| OL
  DB -. discovered jobs to apply to .-> PUP
```

- **Part 1 → Part 3:** `JobAnalyzer` calls Ollama to extract `required_skills`,
  `seniority_level`, `is_remote`, etc., stored next to each raw job.
- **Part 2 → Part 3:** when regex can't classify a field, the extension asks
  Ollama which profile key it maps to (cached); it also generates cover letters
  from your resume + the scraped job description.
- **Part 1 → Part 2:** the scraped/analyzed jobs in `jobs.db` are the pipeline of
  roles you then open and autofill with the extension.

Shared model default: **`gemma4:12b`** (configurable in `scraper/config.yaml`
and the extension popup's Local LLM settings).

## Constraints honored

- No TypeScript (vanilla JS extension, Python scraper). No cloud APIs.
- Config in `config.yaml` (scraper) and `chrome.storage.local` (extension).
- Explicit error handling with structured logs — no silent failures.
- robots.txt respected for Playwright scrapers; max 1 request/sec per domain.
