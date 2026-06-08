"""Per-domain rate limiting and robots.txt enforcement.

Constraint: at most 1 request/second to any single domain. We implement this
with one asyncio.Lock + last-call timestamp per domain, so concurrent scrapers
hitting different domains never block each other, but two coroutines hitting the
same domain are serialized and spaced out.

`RobotsChecker` lazily fetches and caches robots.txt per domain and answers
can_fetch() questions. Playwright scrapers must consult it before navigating.
"""

from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import structlog

log = structlog.get_logger(__name__)


def domain_of(url: str) -> str:
    """Return the netloc (host[:port]) for a URL, lowercased."""
    return urlsplit(url).netloc.lower()


class DomainRateLimiter:
    """Spaces requests so no single domain exceeds `rate_per_second`."""

    def __init__(self, rate_per_second: float = 1.0) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second must be > 0")
        self._min_interval = 1.0 / rate_per_second
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_call: dict[str, float] = {}
        self._guard = asyncio.Lock()

    async def _lock_for(self, domain: str) -> asyncio.Lock:
        # Guard creation of per-domain locks so we don't race on dict insert.
        async with self._guard:
            if domain not in self._locks:
                self._locks[domain] = asyncio.Lock()
            return self._locks[domain]

    async def acquire(self, url: str) -> None:
        """Block until it's safe to make a request to this URL's domain."""
        domain = domain_of(url)
        lock = await self._lock_for(domain)
        async with lock:
            last = self._last_call.get(domain)
            now = time.monotonic()
            if last is not None:
                elapsed = now - last
                wait = self._min_interval - elapsed
                if wait > 0:
                    log.debug("rate_limit.sleep", domain=domain, seconds=round(wait, 3))
                    await asyncio.sleep(wait)
            self._last_call[domain] = time.monotonic()


class RobotsChecker:
    """Fetches and caches robots.txt, answering can_fetch() per URL."""

    def __init__(
        self,
        *,
        user_agent: str = "*",
        enabled: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self._user_agent = user_agent
        self._enabled = enabled
        self._timeout = timeout
        self._parsers: dict[str, RobotFileParser | None] = {}
        self._guard = asyncio.Lock()

    async def _parser_for(self, url: str) -> RobotFileParser | None:
        """Return a cached parser for the URL's domain, fetching if needed.

        Returns None when robots.txt cannot be retrieved; callers treat that as
        "allowed" (standard convention), but we log it explicitly.
        """
        split = urlsplit(url)
        domain = split.netloc.lower()
        async with self._guard:
            if domain in self._parsers:
                return self._parsers[domain]

        robots_url = f"{split.scheme}://{split.netloc}/robots.txt"
        parser: RobotFileParser | None
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.get(robots_url)
            if resp.status_code >= 400:
                # No robots.txt (or blocked) -> conventionally allowed.
                log.info("robots.absent", domain=domain, status=resp.status_code)
                parser = None
            else:
                parser = RobotFileParser()
                parser.parse(resp.text.splitlines())
        except httpx.HTTPError as exc:
            log.warning("robots.fetch_failed", domain=domain, error=str(exc))
            parser = None

        async with self._guard:
            self._parsers[domain] = parser
        return parser

    async def can_fetch(self, url: str) -> bool:
        """Whether `user_agent` may fetch `url` per robots.txt."""
        if not self._enabled:
            return True
        parser = await self._parser_for(url)
        if parser is None:
            return True
        allowed = parser.can_fetch(self._user_agent, url)
        if not allowed:
            log.warning("robots.disallowed", url=url, user_agent=self._user_agent)
        return allowed
