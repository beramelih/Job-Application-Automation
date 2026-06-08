# Part 1 — Job Scraper

Async job scraper for **Greenhouse** and **Lever** (public JSON APIs) plus
best-effort **Indeed** / **LinkedIn** scraping via Playwright + stealth. Results
are normalized into a unified `JobPosting` model and stored in SQLite. An
optional local-LLM pass (Part 3) extracts structured data per job.

## Requirements

- Python 3.11+
- (Optional) [Ollama](https://ollama.com) running locally for the analysis pass

## Install

```bash
cd scraper
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium        # only needed for Indeed/LinkedIn
cp .env.example .env               # optional
```

## Configure

Edit `config.yaml`:

- `sources` — toggle each scraper on/off. Indeed/LinkedIn are **off by default**
  (they are fragile and ToS-restricted).
- `companies.greenhouse` / `companies.lever` — board/company slugs.
- `searches.indeed` / `searches.linkedin` — keyword + location queries.
- `network.rate_limit_per_second` — hard cap of 1 req/s per domain (constraint).
- `network.respect_robots_txt` — robots.txt is enforced for Playwright scrapers.
- `ollama` — base URL, model (default `gemma4:12b`), and whether to analyze.

## Run

```bash
python main.py                     # uses config.yaml
python main.py --config other.yaml
```

You'll see structured logs in the console and a `jobs.db` SQLite file appear.

## Inspect the data

```bash
sqlite3 jobs.db "SELECT source, company, title FROM jobs LIMIT 20;"
sqlite3 jobs.db "SELECT job_id, seniority_level, required_skills FROM analyses LIMIT 10;"
```

## Files

| File | Purpose |
|------|---------|
| `models.py` | `JobPosting` + `JobAnalysis` pydantic models |
| `rate_limiter.py` | per-domain 1 req/s limiter + robots.txt checker |
| `db.py` | `DatabaseManager` (aiosqlite), dedup by URL |
| `scrapers/greenhouse.py` | `GreenhouseScraper` (boards API) |
| `scrapers/lever.py` | `LeverScraper` (postings API) |
| `scrapers/playwright_base.py` | `PlaywrightScraper` base (stealth, UA rotation, delays) |
| `scrapers/indeed.py` / `scrapers/linkedin.py` | best-effort subclasses |
| `ollama_client.py` | async Ollama client (Part 3) |
| `analyzer.py` | `JobAnalyzer` LLM extraction (Part 3) |
| `main.py` | orchestrator (`asyncio.gather`, structlog) |

## Notes

- Indeed and LinkedIn actively block automation and prohibit scraping in their
  terms. The Playwright subclasses are provided as a maintained-by-you scaffold;
  selectors will need updating over time. robots.txt is respected, and if a path
  is disallowed the scraper collects nothing for it.
- All network calls use explicit `try/except` with structured error logs — no
  silent failures. A single failing company or query never aborts the run.
