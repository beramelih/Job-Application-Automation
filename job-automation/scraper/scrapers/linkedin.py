"""LinkedIn scraper (best-effort, Playwright).

WARNING: LinkedIn aggressively detects automation, gates most content behind a
login, and its User Agreement prohibits scraping. This subclass targets the
public "guest" jobs search results, which require no login but are rate-limited
and markup-volatile. robots.txt is enforced by the base class; many LinkedIn
paths are disallowed, in which case goto() returns False and we collect nothing.
"""

from __future__ import annotations

from urllib.parse import urlencode

import structlog
from playwright.async_api import Page

from models import JobPosting, JobSource
from .playwright_base import PlaywrightScraper

log = structlog.get_logger(__name__)

# Public guest endpoint that returns server-rendered job cards.
_BASE = "https://www.linkedin.com/jobs/search"


class LinkedInScraper(PlaywrightScraper):
    source_name = "linkedin"

    def __init__(self, searches: list[dict], **kwargs) -> None:
        super().__init__(**kwargs)
        self._searches = searches

    async def search(self) -> list[JobPosting]:
        results: list[JobPosting] = []
        page = await self.new_page()
        for spec in self._searches:
            query = spec.get("query", "")
            location = spec.get("location", "")
            max_results = int(spec.get("max_results", 15))
            try:
                results.extend(await self._run_query(page, query, location, max_results))
            except Exception as exc:  # noqa: BLE001
                log.error("linkedin.query_failed", query=query, error=str(exc))
        return results

    async def _run_query(
        self, page: Page, query: str, location: str, max_results: int
    ) -> list[JobPosting]:
        url = f"{_BASE}?{urlencode({'keywords': query, 'location': location})}"
        if not await self.goto(page, url):
            return []

        jobs: list[JobPosting] = []
        # Guest results render as <div class="base-card"> with nested anchors.
        cards = page.locator("div.base-card")
        count = min(await cards.count(), max_results)
        log.info("linkedin.cards_found", query=query, count=await cards.count(), using=count)

        for i in range(count):
            card = cards.nth(i)
            try:
                title_el = card.locator("h3.base-search-card__title")
                title = (await title_el.first.inner_text()).strip()

                company_el = card.locator("h4.base-search-card__subtitle")
                company = (
                    (await company_el.first.inner_text()).strip()
                    if await company_el.count()
                    else "unknown"
                )

                loc_el = card.locator("span.job-search-card__location")
                job_location = (
                    (await loc_el.first.inner_text()).strip()
                    if await loc_el.count()
                    else location
                )

                link_el = card.locator("a.base-card__full-link")
                href = await link_el.first.get_attribute("href")
                if not href:
                    continue

                jobs.append(
                    JobPosting.build(
                        title=title,
                        company=company,
                        url=href.split("?")[0],
                        source=JobSource.LINKEDIN,
                        location=job_location,
                        description=None,
                        raw_json={"query": query, "location": location},
                    )
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("linkedin.card_parse_failed", index=i, error=str(exc))
            await self.human_delay()

        log.info("linkedin.query_done", query=query, count=len(jobs))
        return jobs
