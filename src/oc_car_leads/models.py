"""Pydantic models shared by adapters, the pipeline and the notifier."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class SellerType(StrEnum):
    DEALER = "dealer"
    PRIVATE = "private"
    UNKNOWN = "unknown"


class DealBadge(StrEnum):
    GREAT = "great"
    GOOD = "good"
    FAIR = "fair"
    HIGH = "high"
    OVERPRICED = "overpriced"


class ListingStatus(StrEnum):
    ACTIVE = "active"
    REMOVED = "removed"


class LeadStatus(StrEnum):
    NEW = "New"
    CONTACTED = "Contacted"
    NOT_INTERESTED = "Not Interested"
    SOLD_GONE = "Sold/Gone"


class SearchQuery(BaseModel):
    """One search against one source: a single make around a single ZIP."""

    make: str
    models: list[str] = Field(default_factory=list)
    zip: str
    radius_miles: int = 25
    year_min: int | None = None
    year_max: int | None = None
    mileage_max: int | None = None
    price_min: int | None = None
    price_max: int | None = None
    conditions: list[str] = Field(default_factory=lambda: ["used", "cpo"])


class RawListing(BaseModel):
    """What an adapter returns: only publicly shown listing data, never private contact details."""

    source: str
    source_listing_id: str
    url: str
    vin: str | None = None
    year: int | None = None
    make: str | None = None
    model: str | None = None
    trim: str | None = None
    mileage: int | None = None
    price: int | None = None
    condition: str | None = None
    seller_name: str | None = None
    seller_type: SellerType = SellerType.UNKNOWN
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    distance_miles: float | None = None
    deal_badge: DealBadge | None = None
    market_estimate: int | None = None
    days_on_market: int | None = None
    photo_url: str | None = None
    search_zip: str | None = None


class PricePoint(BaseModel):
    price: int
    seen_at: datetime


class Listing(RawListing):
    """A normalized listing as stored, with its history."""

    first_seen: datetime
    last_seen: datetime
    status: ListingStatus = ListingStatus.ACTIVE
    price_history: list[PricePoint] = Field(default_factory=list)
