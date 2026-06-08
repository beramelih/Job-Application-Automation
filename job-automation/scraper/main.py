"""Orchestrator: read config, run all enabled scrapers concurrently, persist.

Flow:
  1. Load config.yaml (+ optional .env overrides).
  2. Build a shared DomainRateLimiter and RobotsChecker.
  3. Instantiate each enabled scraper.
  4. Run them concurrently with asyncio.gather (return_exceptions=True so one
     failing scraper doesn't abort the others).
  5. Save all postings to SQLite (dedup by URL).
  6. Optionally run the LLM JobAnalyzer over unprocessed jobs.

Run:  python main.py  [--config config.yaml]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
from typing import Any

import structlog
import yaml
from dotenv import load_dotenv

from analyzer import JobAnalyzer
from db import DatabaseManager
from models import JobPosting
from ollama_client import OllamaClient
from rate_limiter import DomainRateLimiter, RobotsChecker
from scrapers import (
    GreenhouseScraper,
    IndeedScraper,
    LeverScraper,
    LinkedInScraper,
)


def configure_logging() -> None:
    """Pretty, structured console logging via structlog."""
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="%H:%M:%S"),
            structlog.dev.ConsoleRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
    )


log = structlog.get_logger("main")


def load_config(path: str) -> dict[str, Any]:
    load_dotenv()  # optional .env for overrides/secrets
    try:
        with open(path, "r", encoding="utf-8") as fh:
            config = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        raise SystemExit(f"Config file not found: {path}")
    except yaml.YAMLError as exc:
        raise SystemExit(f"Invalid YAML in {path}: {exc}")

    # Allow environment overrides for the Ollama connection.
    ollama = config.setdefault("ollama", {})
    if os.getenv("OLLAMA_BASE_URL"):
        ollama["base_url"] = os.environ["OLLAMA_BASE_URL"]
    if os.getenv("OLLAMA_MODEL"):
        ollama["model"] = os.environ["OLLAMA_MODEL"]
    return config


def build_scrapers(
    config: dict[str, Any],
    *,
    rate_limiter: DomainRateLimiter,
    robots: RobotsChecker,
) -> list[Any]:
    """Instantiate scrapers for each enabled source."""
    sources = config.get("sources", {})
    companies = config.get("companies", {})
    searches = config.get("searches", {})
    net = config.get("network", {})
    timeout = float(net.get("request_timeout", 30.0))
    scrapers: list[Any] = []

    if sources.get("greenhouse") and companies.get("greenhouse"):
        scrapers.append(
            GreenhouseScraper(
                companies["greenhouse"], rate_limiter=rate_limiter, timeout=timeout
            )
        )
    if sources.get("lever") and companies.get("lever"):
        scrapers.append(
            LeverScraper(
                companies["lever"], rate_limiter=rate_limiter, timeout=timeout
            )
        )
    if sources.get("indeed") and searches.get("indeed"):
        scrapers.append(
            IndeedScraper(
                searches["indeed"],
                rate_limiter=rate_limiter,
                robots=robots,
                min_delay=float(net.get("min_action_delay", 0.5)),
                max_delay=float(net.get("max_action_delay", 2.5)),
            )
        )
    if sources.get("linkedin") and searches.get("linkedin"):
        scrapers.append(
            LinkedInScraper(
                searches["linkedin"],
                rate_limiter=rate_limiter,
                robots=robots,
                min_delay=float(net.get("min_action_delay", 0.5)),
                max_delay=float(net.get("max_action_delay", 2.5)),
            )
        )

    if not scrapers:
        log.warning("no_scrapers_enabled", hint="check `sources` in config.yaml")
    return scrapers


async def run(config: dict[str, Any]) -> None:
    net = config.get("network", {})
    rate_limiter = DomainRateLimiter(
        rate_per_second=float(net.get("rate_limit_per_second", 1.0))
    )
    robots = RobotsChecker(enabled=bool(net.get("respect_robots_txt", True)))

    db = DatabaseManager(config.get("database", {}).get("path", "jobs.db"))
    await db.init()

    scrapers = build_scrapers(config, rate_limiter=rate_limiter, robots=robots)

    # Run all scrapers concurrently; isolate failures per scraper.
    log.info("scrape.start", scrapers=[type(s).__name__ for s in scrapers])
    results = await asyncio.gather(
        *(s.scrape() for s in scrapers), return_exceptions=True
    )

    all_jobs: list[JobPosting] = []
    for scraper, result in zip(scrapers, results):
        if isinstance(result, Exception):
            log.error("scrape.failed", scraper=type(scraper).__name__, error=str(result))
            continue
        all_jobs.extend(result)

    # Persist (dedup by URL inside save_job).
    inserted = 0
    for job in all_jobs:
        try:
            if await db.save_job(job):
                inserted += 1
        except Exception as exc:  # noqa: BLE001 - logged in db, keep going
            log.error("persist.failed", job_id=job.id, error=str(exc))
    log.info("scrape.persisted", scraped=len(all_jobs), new=inserted)

    # Part 3: LLM analysis pass.
    ollama_cfg = config.get("ollama", {})
    if ollama_cfg.get("enabled") and ollama_cfg.get("analyze_after_scrape", True):
        client = OllamaClient(
            base_url=ollama_cfg.get("base_url", "http://localhost:11434"),
            model=ollama_cfg.get("model", "gemma4:12b"),
            timeout=float(ollama_cfg.get("request_timeout", 300.0)),
        )
        analyzer = JobAnalyzer(client, db)
        await analyzer.analyze_unprocessed()

    await db.close()
    log.info("done")


def main() -> None:
    parser = argparse.ArgumentParser(description="Job scraper orchestrator")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    args = parser.parse_args()

    configure_logging()
    config = load_config(args.config)
    asyncio.run(run(config))


if __name__ == "__main__":
    main()
