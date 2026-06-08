"""Greenhouse ATS scraper using the public boards API.

Endpoint (per board/company slug):
    https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true

`content=true` includes the HTML job description in the list response, which
saves us a request per job. The list endpoint is not paginated in the classic
sense (it returns all jobs), but we defensively handle a `meta`/`next` style
cursor in case a board returns one.
"""

from __future__ import annotations

import html
import re
from typing import Any

import httpx
import structlog

from models import JobPosting, JobSource
from rate_limiter import DomainRateLimiter

log = structlog.get_logger(__name__)

_BASE = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: str | None) -> str | None:
    """Greenhouse descriptions are HTML-escaped HTML. Decode to plain text."""
    if not raw:
        return None
    text = html.unescape(raw)
    text = _TAG_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


class GreenhouseScraper:
    """Fetches and normalizes postings for a list of Greenhouse board slugs."""

    source = JobSource.GREENHOUSE

    def __init__(
        self,
        company_slugs: list[str],
        *,
        rate_limiter: DomainRateLimiter,
        timeout: float = 30.0,
    ) -> None:
        self._slugs = company_slugs
        self._rate_limiter = rate_limiter
        self._timeout = timeout

    async def scrape(self) -> list[JobPosting]:
        """Scrape every configured slug, aggregating all postings."""
        results: list[JobPosting] = []
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for slug in self._slugs:
                try:
                    results.extend(await self._scrape_slug(client, slug))
                except httpx.HTTPError as exc:
                    # One bad company shouldn't kill the whole run.
                    log.error("greenhouse.slug_failed", slug=slug, error=str(exc))
        log.info("greenhouse.done", total=len(results), companies=len(self._slugs))
        return results

    async def _scrape_slug(
        self, client: httpx.AsyncClient, slug: str
    ) -> list[JobPosting]:
        url = _BASE.format(slug=slug)
        jobs: list[JobPosting] = []
        page_url: str | None = f"{url}?content=true"

        while page_url:
            await self._rate_limiter.acquire(page_url)
            resp = await client.get(page_url)
            if resp.status_code == 404:
                log.warning("greenhouse.board_not_found", slug=slug)
                return jobs
            resp.raise_for_status()
            payload: dict[str, Any] = resp.json()

            for raw in payload.get("jobs", []):
                posting = self._normalize(slug, raw)
                if posting is not None:
                    jobs.append(posting)

            # Defensive pagination: follow a next cursor if the board exposes one.
            page_url = self._next_page_url(payload)

        log.info("greenhouse.slug_done", slug=slug, count=len(jobs))
        return jobs

    @staticmethod
    def _next_page_url(payload: dict[str, Any]) -> str | None:
        meta = payload.get("meta") or {}
        # Greenhouse boards API generally returns everything at once; this is a
        # forward-compatible guard for any cursor/next link.
        return meta.get("next") or payload.get("next") or None

    def _normalize(self, slug: str, raw: dict[str, Any]) -> JobPosting | None:
        try:
            url = raw.get("absolute_url")
            title = raw.get("title")
            if not url or not title:
                log.warning("greenhouse.skip_incomplete", slug=slug, id=raw.get("id"))
                return None

            location = None
            loc = raw.get("location")
            if isinstance(loc, dict):
                location = loc.get("name")

            company = slug
            company_info = raw.get("company") or {}
            if isinstance(company_info, dict) and company_info.get("name"):
                company = company_info["name"]

            return JobPosting.build(
                title=title,
                company=company,
                url=url,
                source=self.source,
                location=location,
                description=_strip_html(raw.get("content")),
                posted_date=raw.get("updated_at") or raw.get("created_at"),
                raw_json=raw,
            )
        except (KeyError, TypeError, ValueError) as exc:
            log.error("greenhouse.normalize_failed", slug=slug, error=str(exc))
            return None
