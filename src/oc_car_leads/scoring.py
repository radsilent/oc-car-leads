"""Lead scoring. Pure functions only: no database, no network, no clock reads.

Score = sum of weighted signals, capped at 100:
  new listing, price drop (scaled), below the median of comparables (scaled),
  the source's deal badge, and a private-seller boost.
Tier comes from the thresholds in config.yaml (HOT, WARM, WATCH, or none).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median

from .config import ScoringConfig, TierThresholds


@dataclass(frozen=True)
class Comparable:
    make: str | None
    model: str | None
    year: int | None
    mileage: int | None
    price: int | None


@dataclass(frozen=True)
class ScoreInput:
    price: int | None
    previous_price: int | None
    first_seen: datetime
    now: datetime
    comparable_prices: Sequence[int] = ()
    deal_badge: str | None = None
    seller_type: str = "unknown"
    # When the source reports days on market, that beats our own first-seen time
    # (on a first run every listing is "first seen" now).
    days_on_market: int | None = None


@dataclass
class ScoreResult:
    score: int
    tier: str | None
    reasons: list[str] = field(default_factory=list)
    below_market_pct: float | None = None
    price_drop_pct: float | None = None
    comparable_median: int | None = None


def is_comparable(
    target: Comparable, other: Comparable, year_window: int, mileage_band: int
) -> bool:
    if not (target.make and target.model and other.make and other.model):
        return False
    if target.make.lower() != other.make.lower() or target.model.lower() != other.model.lower():
        return False
    if target.year is None or other.year is None or abs(target.year - other.year) > year_window:
        return False
    if (
        target.mileage is not None
        and other.mileage is not None
        and abs(target.mileage - other.mileage) > mileage_band
    ):
        return False
    return other.price is not None and other.price > 0


def comparable_prices(
    target: Comparable, others: Iterable[Comparable], year_window: int, mileage_band: int
) -> list[int]:
    return [
        o.price
        for o in others
        if o is not target
        and o.price is not None
        and is_comparable(target, o, year_window, mileage_band)
    ]


def tier_for(score: int, tiers: TierThresholds) -> str | None:
    if score >= tiers.hot:
        return "HOT"
    if score >= tiers.warm:
        return "WARM"
    if score >= tiers.watch:
        return "WATCH"
    return None


def _scaled(pct: float, threshold: float, full_at: float) -> float:
    """0 below threshold, then rises linearly to 1 at full_at (half credit at the threshold)."""
    if pct < threshold:
        return 0.0
    if full_at <= threshold:
        return 1.0
    return min(1.0, 0.5 + 0.5 * (pct - threshold) / (full_at - threshold))


def score_listing(inp: ScoreInput, cfg: ScoringConfig) -> ScoreResult:
    w = cfg.weights
    total = 0.0
    reasons: list[str] = []
    result = ScoreResult(score=0, tier=None)

    if inp.days_on_market is not None:
        age_hours = inp.days_on_market * 24.0
    else:
        age_hours = (inp.now - inp.first_seen).total_seconds() / 3600
    if 0 <= age_hours <= cfg.new_listing_hours:
        total += w.new_listing
        reasons.append(f"New listing (listed about {age_hours:.0f}h ago)")

    if inp.price and inp.previous_price and inp.price < inp.previous_price:
        drop_pct = (inp.previous_price - inp.price) / inp.previous_price * 100
        result.price_drop_pct = round(drop_pct, 1)
        total += w.price_drop * _scaled(drop_pct, 0.0, cfg.price_drop_full_pct)
        reasons.append(
            f"Price dropped ${inp.previous_price - inp.price:,} ({drop_pct:.1f}%) "
            f"from ${inp.previous_price:,}"
        )

    if inp.price and len(inp.comparable_prices) >= cfg.min_comparables:
        mid = int(median(inp.comparable_prices))
        result.comparable_median = mid
        if mid > 0:
            below = (mid - inp.price) / mid * 100
            result.below_market_pct = round(below, 1)
            share = _scaled(below, cfg.below_market_pct, cfg.below_market_full_pct)
            if share > 0:
                total += w.below_market * share
                reasons.append(
                    f"{below:.1f}% below the median of {len(inp.comparable_prices)} "
                    f"comparables (${mid:,})"
                )

    badge = (inp.deal_badge or "").lower()
    if badge == "great":
        total += w.great_deal_badge
        reasons.append("Source rates it a Great Deal")
    elif badge == "good":
        total += w.good_deal_badge
        reasons.append("Source rates it a Good Deal")

    if inp.seller_type == "private":
        total += w.private_seller
        reasons.append("Private seller")

    result.score = max(0, min(100, round(total)))
    result.tier = tier_for(result.score, cfg.tiers)
    result.reasons = reasons
    return result
