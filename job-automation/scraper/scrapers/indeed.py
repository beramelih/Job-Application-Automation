"""Indeed scraper (best-effort, Playwright).

WARNING: Indeed actively blocks automated traffic (Cloudflare/JS challenges,
frequent markup changes, and its ToS prohibits scraping). This subclass is
provided as a working scaffold with the most common selectors as of writing.
Expect to update selectors, and respect robots.txt (enforced by the base class).
"""

from __future__ import annotations

from urllib.parse import urlencode

import structlog
from playwright.async_api import Page

from models import JobPosting, JobSource
from .playwright_base import PlaywrightScraper

log = structlog.get_logger(__name__)

_BASE = "https://www.indeed.com/jobs"


class IndeedScraper(PlaywrightScraper):
    source_name = "indeed"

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
            except Exception as exc:  # noqa: BLE001 - one query shouldn't kill the rest
                log.error("indeed.query_failed", query=query, error=str(exc))
        return results

    async def _run_query(
        self, page: Page, query: str, location: str, max_results: int
    ) -> list[JobPosting]:
        url = f"{_BASE}?{urlencode({'q': query, 'l': location})}"
        if not await self.goto(page, url):
            return []

        jobs: list[JobPosting] = []
        # Indeed renders result cards as <div class="job_seen_beacon">.
        cards = page.locator("div.job_seen_beacon")
        count = min(await cards.count(), max_results)
        log.info("indeed.cards_found", query=query, count=await cards.count(), using=count)

        for i in range(count):
            card = cards.nth(i)
            try:
                title_el = card.locator("h2.jobTitle a, h2.jobTitle span")
                title = (await title_el.first.inner_text()).strip()

                company_el = card.locator('[data-testid="company-name"]')
                company = (
                    (await company_el.first.inner_text()).strip()
                    if await company_el.count()
                    else "unknown"
                )

                loc_el = card.locator('[data-testid="text-location"]')
                job_location = (
                    (await loc_el.first.inner_text()).strip()
                    if await loc_el.count()
                    else location
                )

                link_el = card.locator("h2.jobTitle a")
                href = await link_el.first.get_attribute("href")
                if not href:
                    continue
                job_url = href if href.startswith("http") else f"https://www.indeed.com{href}"

                jobs.append(
                    JobPosting.build(
                        title=title,
                        company=company,
                        url=job_url,
                        source=JobSource.INDEED,
                        location=job_location,
                        description=None,  # detail page fetch omitted to limit load
                        raw_json={"query": query, "location": location},
                    )
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("indeed.card_parse_failed", index=i, error=str(exc))
            await self.human_delay()

        log.info("indeed.query_done", query=query, count=len(jobs))
        return jobs
