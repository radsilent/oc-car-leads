"""Scrape, store and score. Every scrape is recorded in the runs table with counts and errors."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import AppConfig
from .db import ListingRow, PriceHistoryRow, RunRow, SessionFactory, session_scope, utcnow
from .fetch import Disallowed, FetchError, PoliteClient, SourceBlocked
from .log import get_logger
from .models import ListingStatus, RawListing, SearchQuery
from .scoring import Comparable, ScoreInput, comparable_prices, score_listing
from .sources import ListingSource, get_source

log = get_logger(__name__)


# Queries and filtering -------------------------------------------------------------------


def build_queries(cfg: AppConfig) -> list[SearchQuery]:
    s = cfg.search
    return [
        SearchQuery(
            make=make,
            models=s.models,
            zip=z,
            radius_miles=cfg.region.radius_miles,
            year_min=s.year_min,
            year_max=s.year_max,
            mileage_max=s.mileage_max,
            price_min=s.price_min,
            price_max=s.price_max,
            conditions=list(s.conditions),
        )
        for make in s.makes
        for z in cfg.region.zips
    ]


def _norm(text: str | None) -> str:
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def matches_query(listing: RawListing, query: SearchQuery) -> bool:
    if listing.make and _norm(listing.make) != _norm(query.make):
        return False
    if query.models:
        allowed = {_norm(m) for m in query.models}
        model = _norm(listing.model)
        # "RAV4" also admits "RAV4 Hybrid": allowlists name families, not exact trims.
        if not any(model == a or model.startswith(a) for a in allowed):
            return False
    if listing.condition and query.conditions and listing.condition not in query.conditions:
        return False
    if query.year_min and listing.year and listing.year < query.year_min:
        return False
    if query.year_max and listing.year and listing.year > query.year_max:
        return False
    if query.mileage_max and listing.mileage and listing.mileage > query.mileage_max:
        return False
    if query.price_min and listing.price and listing.price < query.price_min:
        return False
    return not (query.price_max and listing.price and listing.price > query.price_max)


def dedupe_raw(listings: Iterable[RawListing]) -> list[RawListing]:
    """Collapse the same listing seen from several ZIP searches, keeping the closest one."""
    best: dict[tuple[str, str], RawListing] = {}
    for item in listings:
        key = (item.source, item.source_listing_id)
        current = best.get(key)
        if current is None:
            best[key] = item
            continue
        if item.distance_miles is not None and (
            current.distance_miles is None or item.distance_miles < current.distance_miles
        ):
            best[key] = item
    return list(best.values())


# Storage ---------------------------------------------------------------------------------


@dataclass
class UpsertStats:
    seen: int = 0
    new: int = 0
    price_drops: int = 0
    new_ids: list[int] = field(default_factory=list)


_COPY_FIELDS = (
    "url", "vin", "year", "make", "model", "trim", "mileage", "condition", "seller_name",
    "city", "state", "zip", "distance_miles", "search_zip", "deal_badge", "market_estimate",
    "days_on_market", "photo_url",
)  # fmt: skip


def upsert_listings(session: Session, listings: Sequence[RawListing], now: datetime) -> UpsertStats:
    stats = UpsertStats()
    for raw in listings:
        stats.seen += 1
        row = session.scalars(
            select(ListingRow).where(
                ListingRow.source == raw.source,
                ListingRow.source_listing_id == raw.source_listing_id,
            )
        ).one_or_none()
        if row is None:
            row = ListingRow(
                source=raw.source,
                source_listing_id=raw.source_listing_id,
                first_seen=now,
                last_seen=now,
                status=ListingStatus.ACTIVE.value,
                seller_type=raw.seller_type.value,
                price=raw.price,
                lead_score=0,
                deal_reasons=[],
                lead_status="New",
                notes="",
            )
            for name in _COPY_FIELDS:
                setattr(row, name, _plain(getattr(raw, name)))
            session.add(row)
            session.flush()
            if raw.price:
                row.prices.append(PriceHistoryRow(price=raw.price, seen_at=now))
            stats.new += 1
            stats.new_ids.append(row.id)
            continue

        for name in _COPY_FIELDS:
            value = _plain(getattr(raw, name))
            if value is not None:
                setattr(row, name, value)
        row.seller_type = raw.seller_type.value
        row.last_seen = now
        if row.status != ListingStatus.ACTIVE.value:
            row.status = ListingStatus.ACTIVE.value
        if raw.price and raw.price != row.price:
            if row.price and raw.price < row.price:
                stats.price_drops += 1
            row.price = raw.price
            row.prices.append(PriceHistoryRow(price=raw.price, seen_at=now))
    session.flush()
    return stats


def _plain(value: object) -> object:
    return getattr(value, "value", value)


def link_duplicates(session: Session) -> None:
    """Cross-site matching: rows sharing a VIN point at one canonical row (the cheapest)."""
    rows = session.scalars(
        select(ListingRow).where(ListingRow.vin.is_not(None), ListingRow.status == "active")
    ).all()
    groups: dict[str, list[ListingRow]] = {}
    for row in rows:
        if row.vin:
            groups.setdefault(row.vin.upper(), []).append(row)
    for group in groups.values():
        group.sort(key=lambda r: (r.price is None, r.price or 0, r.id))
        canonical = group[0]
        canonical.duplicate_of_id = None
        for other in group[1:]:
            other.duplicate_of_id = canonical.id


def mark_removed(session: Session, now: datetime, after_hours: float) -> int:
    cutoff = now - timedelta(hours=after_hours)
    stale = session.scalars(
        select(ListingRow).where(ListingRow.status == "active", ListingRow.last_seen < cutoff)
    ).all()
    for row in stale:
        row.status = ListingStatus.REMOVED.value
    return len(stale)


# Scoring ---------------------------------------------------------------------------------


def previous_price(row: ListingRow) -> int | None:
    """The last recorded price that differs from the current one."""
    for point in reversed(row.prices):
        if point.price != row.price:
            return point.price
    return None


def score_all(session: Session, cfg: AppConfig, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    rows = session.scalars(select(ListingRow).where(ListingRow.status == "active")).all()
    comps = {r.id: Comparable(r.make, r.model, r.year, r.mileage, r.price) for r in rows}
    pool = list(comps.values())
    counts = {"HOT": 0, "WARM": 0, "WATCH": 0, "scored": 0}
    for row in rows:
        if row.duplicate_of_id is not None:
            row.lead_score, row.lead_tier, row.deal_reasons = (
                0,
                None,
                ["Same VIN as another listing"],
            )
            continue
        target = comps[row.id]
        prices = comparable_prices(target, pool, cfg.scoring.year_window, cfg.scoring.mileage_band)
        result = score_listing(
            ScoreInput(
                price=row.price,
                previous_price=previous_price(row),
                first_seen=row.first_seen,
                now=now,
                comparable_prices=prices,
                deal_badge=row.deal_badge,
                seller_type=row.seller_type,
                days_on_market=row.days_on_market,
            ),
            cfg.scoring,
        )
        row.lead_score = result.score
        row.lead_tier = result.tier
        row.deal_reasons = result.reasons
        row.below_market_pct = result.below_market_pct
        row.comparable_median = result.comparable_median
        row.scored_at = now
        counts["scored"] += 1
        if result.tier:
            counts[result.tier] += 1
    return counts


# Orchestration ---------------------------------------------------------------------------


def enabled_sources(cfg: AppConfig, only: Sequence[str] | None = None) -> list[tuple[str, dict]]:
    out = []
    for name, source_cfg in cfg.file.sources.items():
        if not source_cfg.enabled or (only and name not in only):
            continue
        out.append((name, source_cfg.options))
    return out


def run_scrape(
    cfg: AppConfig,
    factory: SessionFactory,
    client: PoliteClient | None = None,
    only: Sequence[str] | None = None,
    now: datetime | None = None,
) -> int:
    """Fetch every enabled source, store results, score. Returns the run id."""
    own_client = client is None
    client = client or PoliteClient(cfg.file.fetch)
    now = now or utcnow()
    with session_scope(factory) as session:
        run = RunRow(kind="scrape", started_at=now, status="running", source_stats={}, errors=[])
        session.add(run)
        session.flush()
        run_id = run.id

    collected: list[RawListing] = []
    source_stats: dict[str, Any] = {}
    errors: list[str] = []
    queries = build_queries(cfg)
    try:
        for name, options in enabled_sources(cfg, only):
            stat: dict[str, object] = {"status": "ok", "listings": 0, "queries": 0, "skipped": 0}
            source_stats[name] = stat
            try:
                source: ListingSource = get_source(name)(client, options)
            except KeyError as exc:
                stat["status"] = "unknown source"
                errors.append(str(exc))
                continue
            for query in queries:
                try:
                    found = source.search(query)
                except SourceBlocked as exc:
                    stat["status"] = "blocked"
                    stat["detail"] = str(exc)
                    errors.append(f"{name}: {exc}")
                    log.warning("source.blocked", source=name, detail=str(exc))
                    break
                except Disallowed as exc:
                    stat["skipped"] = int(str(stat["skipped"])) + 1
                    stat["detail"] = str(exc)
                    log.info("source.disallowed", source=name, detail=str(exc))
                    continue
                except (FetchError, ValueError) as exc:
                    stat["status"] = "errors"
                    errors.append(f"{name} {query.zip}: {exc}")
                    log.warning("source.error", source=name, zip=query.zip, error=str(exc))
                    continue
                stat["queries"] = int(str(stat["queries"])) + 1
                kept = [item for item in found if matches_query(item, query)]
                stat["listings"] = int(str(stat["listings"])) + len(kept)
                collected.extend(kept)
                log.info(
                    "source.page", source=name, zip=query.zip, found=len(found), kept=len(kept)
                )
    finally:
        if own_client:
            client.close()

    unique = dedupe_raw(collected)
    with session_scope(factory) as session:
        stats = upsert_listings(session, unique, now)
        link_duplicates(session)
        removed = mark_removed(session, now, cfg.scoring.removed_after_hours)
        counts = score_all(session, cfg, now)
        done = session.get(RunRow, run_id)
        assert done is not None
        run = done
        run.finished_at = utcnow()
        run.listings_seen = stats.seen
        run.new_listings = stats.new
        run.price_drops = stats.price_drops
        run.removed = removed
        source_stats["leads"] = counts
        run.source_stats = source_stats
        run.errors = errors
        any_ok = any(
            isinstance(v, dict) and v.get("status") == "ok"
            for k, v in source_stats.items()
            if k != "leads"
        )
        run.status = "ok" if not errors else ("partial" if any_ok else "failed")
    log.info(
        "run.done", run_id=run_id, seen=stats.seen, new=stats.new, drops=stats.price_drops,
        removed=removed, **{k.lower(): v for k, v in counts.items()},
    )  # fmt: skip
    return run_id


def run_score(cfg: AppConfig, factory: SessionFactory) -> dict[str, int]:
    with session_scope(factory) as session:
        link_duplicates(session)
        return score_all(session, cfg)
