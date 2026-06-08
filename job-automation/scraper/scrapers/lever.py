"""Lever ATS scraper using the public postings API.

Endpoint (per company slug):
    https://api.lever.co/v0/postings/{slug}?mode=json

Returns a flat JSON array of postings. No pagination.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import httpx
import structlog

from models import JobPosting, JobSource
from rate_limiter import DomainRateLimiter

log = structlog.get_logger(__name__)

_BASE = "https://api.lever.co/v0/postings/{slug}?mode=json"
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: str | None) -> str | None:
    if not raw:
        return None
    text = _TAG_RE.sub(" ", raw)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _epoch_ms_to_iso(value: Any) -> str | None:
    """Lever's `createdAt` is epoch milliseconds."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
    except (ValueError, TypeError, OverflowError):
        return None


class LeverScraper:
    """Fetches and normalizes postings for a list of Lever company slugs."""

    source = JobSource.LEVER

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
        results: list[JobPosting] = []
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            for slug in self._slugs:
                try:
                    results.extend(await self._scrape_slug(client, slug))
                except httpx.HTTPError as exc:
                    log.error("lever.slug_failed", slug=slug, error=str(exc))
        log.info("lever.done", total=len(results), companies=len(self._slugs))
        return results

    async def _scrape_slug(
        self, client: httpx.AsyncClient, slug: str
    ) -> list[JobPosting]:
        url = _BASE.format(slug=slug)
        await self._rate_limiter.acquire(url)
        resp = await client.get(url)
        if resp.status_code == 404:
            log.warning("lever.company_not_found", slug=slug)
            return []
        resp.raise_for_status()

        payload = resp.json()
        if not isinstance(payload, list):
            log.error("lever.unexpected_payload", slug=slug, type=type(payload).__name__)
            return []

        jobs: list[JobPosting] = []
        for raw in payload:
            posting = self._normalize(slug, raw)
            if posting is not None:
                jobs.append(posting)
        log.info("lever.slug_done", slug=slug, count=len(jobs))
        return jobs

    def _normalize(self, slug: str, raw: dict[str, Any]) -> JobPosting | None:
        try:
            url = raw.get("hostedUrl") or raw.get("applyUrl")
            title = raw.get("text")
            if not url or not title:
                log.warning("lever.skip_incomplete", slug=slug, id=raw.get("id"))
                return None

            categories = raw.get("categories") or {}
            location = categories.get("location") if isinstance(categories, dict) else None

            # Lever splits description into HTML and plaintext; prefer plaintext.
            description = raw.get("descriptionPlain") or _strip_html(
                raw.get("description")
            )

            return JobPosting.build(
                title=title,
                company=slug,
                url=url,
                source=self.source,
                location=location,
                description=description,
                posted_date=_epoch_ms_to_iso(raw.get("createdAt")),
                raw_json=raw,
            )
        except (KeyError, TypeError, ValueError) as exc:
            log.error("lever.normalize_failed", slug=slug, error=str(exc))
            return None
