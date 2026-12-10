"""A polite HTTP client: robots.txt, per-domain rate limit, backoff, and block detection.

It never tries to get around a block. No CAPTCHA solving, no proxy rotation, no
disguised User-Agent. A blocked source raises SourceBlocked and the run moves on.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .config import FetchConfig
from .log import get_logger
from .robots import RobotsRules

log = get_logger(__name__)

# Markers of an anti-bot interstitial rather than a real page. Kept specific on purpose:
# ordinary pages can mention "captcha" in a script name.
BLOCK_MARKERS = (
    "<title>Attention Required! | Cloudflare</title>",
    "<title>Just a moment...</title>",
    "cf-chl-bypass",
    "px-captcha",
    "<title>Access Denied</title>",
    "perimeterx",
)
RETRY_STATUSES = {429, 500, 502, 503, 504}
BLOCK_STATUSES = {401, 403, 451}


class FetchError(Exception):
    """A fetch failed after retries."""


class SourceBlocked(FetchError):
    """The site refused us (403, interstitial, or unreadable robots.txt). Stop this source."""


class Disallowed(FetchError):
    """robots.txt disallows this URL for our User-Agent. Skip it."""


@dataclass
class FetchResult:
    url: str
    status: int
    text: str


def looks_blocked(status: int, text: str) -> bool:
    if status in BLOCK_STATUSES:
        return True
    head = text[:20000]
    return any(marker in head for marker in BLOCK_MARKERS)


class PoliteClient:
    def __init__(
        self,
        config: FetchConfig,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._sleep = sleep
        self._clock = clock
        self._client = httpx.Client(
            headers={
                "User-Agent": config.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.8",
            },
            timeout=config.timeout_seconds,
            follow_redirects=True,
            transport=transport,
        )
        self._robots: dict[str, RobotsRules] = {}
        self._last_request: dict[str, float] = {}
        self._blocks: dict[str, int] = {}
        self._locks: dict[str, threading.Lock] = {}

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _lock(self, host: str) -> threading.Lock:
        return self._locks.setdefault(host, threading.Lock())

    def _wait_turn(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            delay = random.uniform(self.config.min_delay_seconds, self.config.max_delay_seconds)
            remaining = delay - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._clock()

    def _raw_get(self, url: str) -> httpx.Response:
        host = urlsplit(url).netloc
        attempt = 0
        while True:
            self._wait_turn(host)
            try:
                response = self._client.get(url)
            except httpx.TransportError as exc:
                if attempt >= self.config.max_retries:
                    raise FetchError(f"{url}: {exc}") from exc
            else:
                if response.status_code not in RETRY_STATUSES:
                    return response
                if attempt >= self.config.max_retries:
                    return response
            backoff = min(60.0, 2.0 ** (attempt + 1)) + random.uniform(0, 1)
            log.info("fetch.backoff", url=url, attempt=attempt + 1, seconds=round(backoff, 1))
            self._sleep(backoff)
            attempt += 1

    def robots_for(self, url: str) -> RobotsRules:
        parts = urlsplit(url)
        host = parts.netloc
        if host in self._robots:
            return self._robots[host]
        robots_url = f"{parts.scheme}://{host}/robots.txt"
        response = self._raw_get(robots_url)
        if response.status_code == 404:
            rules = RobotsRules("", self.config.user_agent)
        elif response.status_code == 200 and not looks_blocked(200, response.text):
            rules = RobotsRules(response.text, self.config.user_agent)
        else:
            raise SourceBlocked(
                f"robots.txt at {robots_url} was not readable (HTTP {response.status_code}); "
                "skipping this source rather than guessing what it allows"
            )
        self._robots[host] = rules
        return rules

    def get(self, url: str) -> FetchResult:
        host = urlsplit(url).netloc
        with self._lock(host):
            if self._blocks.get(host, 0) >= self.config.max_blocks_per_source:
                raise SourceBlocked(f"{host} blocked us earlier in this run")
            if not self.robots_for(url).can_fetch(url):
                raise Disallowed(f"robots.txt disallows {url}")
            response = self._raw_get(url)
            text = response.text
            if looks_blocked(response.status_code, text):
                self._blocks[host] = self._blocks.get(host, 0) + 1
                log.warning("fetch.blocked", url=url, status=response.status_code)
                raise SourceBlocked(f"{host} refused the request (HTTP {response.status_code})")
            if response.status_code >= 400:
                raise FetchError(f"{url}: HTTP {response.status_code}")
            return FetchResult(url=str(response.url), status=response.status_code, text=text)

    def get_rendered(self, url: str) -> FetchResult:
        """Render with headless Chromium. Only for pages that need JavaScript.

        Same robots and rate-limit rules apply. Needs the optional "browser" extra.
        """
        if not self.config.playwright_fallback:
            raise FetchError("playwright_fallback is off in config.yaml")
        host = urlsplit(url).netloc
        with self._lock(host):
            if not self.robots_for(url).can_fetch(url):
                raise Disallowed(f"robots.txt disallows {url}")
            self._wait_turn(host)
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:  # pragma: no cover - optional dependency
                raise FetchError("install the browser extra: uv sync --extra browser") from exc
            with sync_playwright() as pw:  # pragma: no cover - needs a browser
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page(user_agent=self.config.user_agent)
                response = page.goto(url, wait_until="networkidle")
                status = response.status if response else 0
                text = page.content()
                browser.close()
            if looks_blocked(status, text):  # pragma: no cover
                self._blocks[host] = self._blocks.get(host, 0) + 1
                raise SourceBlocked(f"{host} refused the rendered request (HTTP {status})")
            return FetchResult(url=url, status=status, text=text)  # pragma: no cover
