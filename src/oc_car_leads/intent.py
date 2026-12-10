"""Find public posts where people say they want to buy (or sell) a car, through a search API.

Only search-engine results are read (title, link, snippet, date). The platforms' own pages are
never fetched, and no names, phone numbers or emails are stored. Each post is scored for buying
intent, the model wanted, a budget, a local place and how recent it is; Aden replies on the
platform where it was posted.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import AppConfig, IntentConfig
from .db import IntentPostRow, get_meta, set_meta, utcnow
from .log import get_logger

log = get_logger(__name__)

INTENT_STATUSES = ["New", "Replied", "Became a lead", "Not relevant"]

BUY_PHRASES = (
    "looking to buy", "looking for a", "looking for an", "want to buy", "wanting to buy",
    "plan to buy", "planning to buy", "shopping for", "in the market for", "should i buy",
    "which should i", "help me choose", "recommend a dealer", "dealer recommendation",
    "best place to buy", "where to buy", "first car", "budget is", "my budget", "trying to find",
    "need a car", "need a reliable", "what car should", "buying advice", "worth it",
    "negotiate", "out the door", "otd", "test drive", "lease or buy",
)  # fmt: skip
SELL_PHRASES = ("selling my", "for sale", "fs:", "trade in my", "trade-in value", "sell my")
NOT_A_LEAD = (
    "recall", "review:", "for sale by dealer", "press release", "news", "job", "hiring",
)  # fmt: skip
BUDGET_RE = re.compile(
    r"(?:budget|under|max|around|up to|about)?\s*\$\s?(\d{1,3}(?:,\d{3})+|\d{1,3}\s?k|\d{4,6})",
    re.IGNORECASE,
)


@dataclass
class SearchHit:
    url: str
    title: str
    snippet: str
    published_at: datetime | None = None


@dataclass
class IntentScore:
    score: int
    kind: str
    model: str | None
    budget: int | None
    place: str | None
    reasons: list[str] = field(default_factory=list)


class SearchProvider(Protocol):
    def search(self, query: str, *, domains: list[str], days: int) -> list[SearchHit]: ...


class NotConfigured(Exception):
    """The search API key is missing."""


class TavilyProvider:
    """Tavily search API. Free plan: 1,000 searches a month, no card. https://tavily.com"""

    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        if not api_key:
            raise NotConfigured(
                "TAVILY_API_KEY is empty in .env. Get a free key at https://app.tavily.com"
            )
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=30)

    def search(self, query: str, *, domains: list[str], days: int) -> list[SearchHit]:
        time_range = "week" if days <= 7 else "month" if days <= 31 else "year"
        response = self.client.post(
            self.URL,
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "query": query,
                "search_depth": "basic",
                "max_results": 10,
                "time_range": time_range,
                "include_domains": domains,
            },
        )
        response.raise_for_status()
        hits = []
        for item in response.json().get("results", []):
            url = str(item.get("url") or "")
            if not url:
                continue
            hits.append(
                SearchHit(
                    url=url,
                    title=str(item.get("title") or ""),
                    snippet=str(item.get("content") or ""),
                    published_at=_parse_date(item.get("published_date")),
                )
            )
        return hits


class ExaProvider:
    """Exa search API. Free monthly credit, no card. https://exa.ai"""

    URL = "https://api.exa.ai/search"

    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        if not api_key:
            raise NotConfigured("EXA_API_KEY is empty in .env. Get a free key at https://exa.ai")
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=30)

    def search(self, query: str, *, domains: list[str], days: int) -> list[SearchHit]:
        since = (utcnow() - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        response = self.client.post(
            self.URL,
            headers={"x-api-key": self.api_key},
            json={
                "query": query,
                "numResults": 10,
                "includeDomains": domains,
                "startPublishedDate": since,
                "contents": {"highlights": {"numSentences": 3}},
            },
        )
        response.raise_for_status()
        hits = []
        for item in response.json().get("results", []):
            url = str(item.get("url") or "")
            if not url:
                continue
            snippet = " ".join(str(h) for h in item.get("highlights") or []) or str(
                item.get("text") or ""
            )
            hits.append(
                SearchHit(
                    url=url,
                    title=str(item.get("title") or ""),
                    snippet=snippet[:1500],
                    published_at=_parse_date(item.get("publishedDate")),
                )
            )
        return hits


def _parse_date(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d",
        "%a, %d %b %Y %H:%M:%S %Z",
    ):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def build_provider(cfg: AppConfig) -> SearchProvider:
    choice = cfg.file.intent.provider
    settings = cfg.settings
    if choice == "exa" or (
        choice == "auto" and not settings.tavily_api_key and settings.exa_api_key
    ):
        return ExaProvider(settings.exa_api_key)
    if choice == "auto" and not settings.tavily_api_key:
        raise NotConfigured(
            "No search key yet: set TAVILY_API_KEY (app.tavily.com) or EXA_API_KEY (exa.ai) in .env"
        )
    return TavilyProvider(settings.tavily_api_key)


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix("www.").removeprefix("old.").removeprefix("m.")
    return urlunsplit(("https", host, parts.path.rstrip("/"), "", ""))


def all_queries(intent: IntentConfig) -> list[str]:
    combos = itertools.product(intent.queries, intent.models, intent.places)
    return [q.format(model=m, place=p) for q, m, p in combos]


def next_queries(session: Session, intent: IntentConfig) -> list[str]:
    """The next slice of queries, rotating through every combination across runs."""
    queries = all_queries(intent)
    if not queries:
        return []
    start = int(get_meta(session, "intent_offset") or 0) % len(queries)
    count = min(intent.max_queries_per_run, len(queries))
    chosen = [queries[(start + i) % len(queries)] for i in range(count)]
    set_meta(session, "intent_offset", str((start + count) % len(queries)))
    return chosen


def _parse_budget(text: str) -> int | None:
    best = None
    for match in BUDGET_RE.finditer(text):
        raw = match.group(1).lower().replace(",", "").replace(" ", "")
        value = int(raw[:-1]) * 1000 if raw.endswith("k") else int(raw)
        if 2000 <= value <= 150000:
            best = value if best is None else max(best, value)
    return best


def score_hit(hit: SearchHit, intent: IntentConfig, now: datetime) -> IntentScore:
    text = f"{hit.title} {hit.snippet}".lower()
    reasons: list[str] = []
    score = 0
    kind = "buy"

    buy_hits = [p for p in BUY_PHRASES if p in text]
    sell_hits = [p for p in SELL_PHRASES if p in text]
    if buy_hits:
        score += min(40, 25 + 5 * (len(buy_hits) - 1))
        reasons.append(f"Buying language: “{buy_hits[0]}”")
    elif sell_hits:
        kind = "sell"
        score += 20
        reasons.append(f"Selling or trading in: “{sell_hits[0]}”")
    if any(p in text for p in NOT_A_LEAD):
        score -= 25
        reasons.append("Looks like news, a review or a job post")

    model = next((m for m in intent.models if m.lower() in text), None)
    if model:
        score += 15
        reasons.append(f"Mentions the {model}")

    budget = _parse_budget(f"{hit.title} {hit.snippet}")
    if budget:
        score += 10
        reasons.append(f"Budget about ${budget:,}")

    broad = {"orange county", "socal", "southern california"}
    ordered = sorted(intent.places, key=lambda p: p.lower() in broad)  # cities before regions
    place = next((p for p in ordered if p.lower() in text), None)
    if place is None and re.search(r"\b(oc|orange county|949|714|657)\b", text):
        place = "Orange County"
    if place:
        score += 20
        reasons.append(f"Local: {place}")

    if hit.published_at:
        age = now - hit.published_at
        if age <= timedelta(days=3):
            score += 15
            reasons.append("Posted in the last 3 days")
        elif age <= timedelta(days=intent.days):
            score += 8
            reasons.append(f"Posted {age.days} days ago")
        else:
            score -= 20
            reasons.append(f"Older post ({age.days} days)")

    return IntentScore(max(0, min(100, score)), kind, model, budget, place, reasons)


@dataclass
class IntentRunStats:
    queries: int = 0
    hits: int = 0
    new: int = 0
    errors: list[str] = field(default_factory=list)


def run_intent(
    session: Session,
    cfg: AppConfig,
    provider: SearchProvider | None = None,
    now: datetime | None = None,
) -> IntentRunStats:
    intent = cfg.file.intent
    stats = IntentRunStats()
    if not intent.enabled:
        return stats
    provider = provider or build_provider(cfg)
    now = now or utcnow()
    seen = {canonical_url(u) for u in session.scalars(select(IntentPostRow.url))}
    for query in next_queries(session, intent):
        stats.queries += 1
        try:
            hits = provider.search(query, domains=intent.domains, days=intent.days)
        except httpx.HTTPError as exc:
            stats.errors.append(f"{query}: {exc}")
            log.warning("intent.search_failed", query=query, error=str(exc))
            continue
        for hit in hits:
            stats.hits += 1
            url = canonical_url(hit.url)
            if url in seen:
                continue
            seen.add(url)
            result = score_hit(hit, intent, now)
            if result.score <= 0:
                continue
            session.add(
                IntentPostRow(
                    url=url,
                    domain=urlsplit(url).netloc,
                    title=hit.title[:500],
                    snippet=hit.snippet[:1500],
                    published_at=hit.published_at,
                    found_at=now,
                    query=query,
                    kind=result.kind,
                    model=result.model,
                    budget=result.budget,
                    place=result.place,
                    score=result.score,
                    reasons=result.reasons,
                    status="New",
                    notes="",
                    alerted=False,
                )
            )
            stats.new += 1
    set_meta(session, "intent_last_run", now.strftime("%Y-%m-%d %H:%M UTC"))
    session.flush()
    log.info("intent.done", queries=stats.queries, hits=stats.hits, new=stats.new)
    return stats


def notify_intent(session: Session, cfg: AppConfig) -> int:
    """One email listing new high-scoring posts. Returns how many were included."""
    from .notify import NotConfigured as EmailNotConfigured
    from .notify import build_sender, render

    rows = session.scalars(
        select(IntentPostRow)
        .where(
            IntentPostRow.alerted.is_(False),
            IntentPostRow.status == "New",
            IntentPostRow.score >= cfg.file.intent.alert_min_score,
        )
        .order_by(IntentPostRow.score.desc())
    ).all()
    if not rows:
        return 0
    try:
        sender = build_sender(cfg.settings)
    except EmailNotConfigured:
        return 0
    html, text = render("intent", posts=rows, dashboard_url=cfg.settings.dashboard_url.rstrip("/"))
    count = len(rows)
    sender.send(f"{count} people looking for a car near you", html, text, cfg.settings.recipients)
    for row in rows:
        row.alerted = True
    return count
