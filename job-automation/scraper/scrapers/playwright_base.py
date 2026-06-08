"""Playwright base scraper with stealth, UA rotation, and human-like delays.

This is best-effort scraping for sites without a public API (Indeed/LinkedIn).
Those sites actively fight automation and change their markup frequently, so the
subclasses' selectors WILL rot over time. The base class provides the shared
machinery:

  * playwright-stealth patches to reduce headless-browser fingerprinting
  * rotating, realistic user agents
  * random 0.5s-2.5s delays between actions
  * robots.txt enforcement (refuse to navigate to disallowed URLs)
  * per-domain rate limiting (<= 1 req/s)

Subclasses implement `search()` to produce JobPosting objects.
"""

from __future__ import annotations

import asyncio
import random
from abc import ABC, abstractmethod

import structlog
from playwright.async_api import Browser, BrowserContext, Page, async_playwright

try:
    # playwright-stealth's API has shifted across versions; support both.
    from playwright_stealth import stealth_async  # type: ignore
except ImportError:  # pragma: no cover - depends on installed version
    stealth_async = None  # type: ignore

from models import JobPosting
from rate_limiter import DomainRateLimiter, RobotsChecker

log = structlog.get_logger(__name__)

# A small pool of realistic desktop user agents to rotate through.
_USER_AGENTS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
]


class PlaywrightScraper(ABC):
    """Base class for browser-driven scrapers."""

    #: Subclasses set this; used for logging and robots user-agent matching.
    source_name: str = "playwright"

    def __init__(
        self,
        *,
        rate_limiter: DomainRateLimiter,
        robots: RobotsChecker,
        headless: bool = True,
        min_delay: float = 0.5,
        max_delay: float = 2.5,
    ) -> None:
        self._rate_limiter = rate_limiter
        self._robots = robots
        self._headless = headless
        self._min_delay = min_delay
        self._max_delay = max_delay
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

    # ----- lifecycle -------------------------------------------------------

    async def scrape(self) -> list[JobPosting]:
        """Open a browser, run the subclass `search()`, and clean up."""
        async with async_playwright() as pw:
            self._browser = await pw.chromium.launch(headless=self._headless)
            user_agent = random.choice(_USER_AGENTS)
            self._context = await self._browser.new_context(
                user_agent=user_agent,
                viewport={"width": 1366, "height": 850},
                locale="en-US",
            )
            log.info("playwright.launch", source=self.source_name, ua=user_agent)
            try:
                return await self.search()
            except Exception as exc:  # noqa: BLE001 - log then re-raise per "no silent failures"
                log.error("playwright.search_failed", source=self.source_name, error=str(exc))
                raise
            finally:
                await self._context.close()
                await self._browser.close()
                self._browser = None
                self._context = None

    async def new_page(self) -> Page:
        """Create a stealth-patched page within the shared context."""
        if self._context is None:
            raise RuntimeError("new_page() called outside of scrape() lifecycle")
        page = await self._context.new_page()
        if stealth_async is not None:
            try:
                await stealth_async(page)
            except Exception as exc:  # noqa: BLE001 - stealth is best-effort
                log.warning("playwright.stealth_failed", error=str(exc))
        else:
            log.warning("playwright.stealth_unavailable")
        return page

    # ----- helpers for subclasses -----------------------------------------

    async def human_delay(self) -> None:
        """Sleep a random human-like interval between actions."""
        await asyncio.sleep(random.uniform(self._min_delay, self._max_delay))

    async def goto(self, page: Page, url: str, *, wait_until: str = "domcontentloaded") -> bool:
        """Navigate after checking robots.txt and the rate limiter.

        Returns False (without navigating) if robots.txt disallows the URL.
        """
        if not await self._robots.can_fetch(url):
            log.warning("playwright.robots_blocked", source=self.source_name, url=url)
            return False
        await self._rate_limiter.acquire(url)
        await page.goto(url, wait_until=wait_until)
        await self.human_delay()
        return True

    @abstractmethod
    async def search(self) -> list[JobPosting]:
        """Subclasses implement the site-specific scraping flow."""
        raise NotImplementedError
