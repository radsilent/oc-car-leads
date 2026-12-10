"""Database schema (SQLAlchemy 2.0) and session helpers.

SQLite by default, Postgres through DATABASE_URL.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC, always hand back timezone-aware datetimes (SQLite drops tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC) if value is not None else None

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value


class Base(DeclarativeBase):
    pass


class ListingRow(Base):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "source_listing_id", name="uq_listing_source_id"),
        Index("ix_listings_vin", "vin"),
        Index("ix_listings_tier", "lead_tier"),
        Index("ix_listings_make_model_year", "make", "model", "year"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(40))
    source_listing_id: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(Text)
    vin: Mapped[str | None] = mapped_column(String(17))
    year: Mapped[int | None] = mapped_column(Integer)
    make: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str | None] = mapped_column(String(80))
    trim: Mapped[str | None] = mapped_column(String(160))
    mileage: Mapped[int | None] = mapped_column(Integer)
    price: Mapped[int | None] = mapped_column(Integer)
    condition: Mapped[str | None] = mapped_column(String(10))
    seller_name: Mapped[str | None] = mapped_column(String(200))
    seller_type: Mapped[str] = mapped_column(String(10), default="unknown")
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(20))
    zip: Mapped[str | None] = mapped_column(String(10))
    distance_miles: Mapped[float | None] = mapped_column(Float)
    search_zip: Mapped[str | None] = mapped_column(String(10))
    deal_badge: Mapped[str | None] = mapped_column(String(20))
    market_estimate: Mapped[int | None] = mapped_column(Integer)
    days_on_market: Mapped[int | None] = mapped_column(Integer)
    photo_url: Mapped[str | None] = mapped_column(Text)
    first_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(10), default="active")
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"))

    lead_score: Mapped[int] = mapped_column(Integer, default=0)
    lead_tier: Mapped[str | None] = mapped_column(String(10))
    deal_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    below_market_pct: Mapped[float | None] = mapped_column(Float)
    # Filled from the free NHTSA VIN decoder.
    drive_type: Mapped[str | None] = mapped_column(String(40))
    body_class: Mapped[str | None] = mapped_column(String(60))
    fuel_type: Mapped[str | None] = mapped_column(String(40))
    engine: Mapped[str | None] = mapped_column(String(60))
    vin_decoded_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    comparable_median: Mapped[int | None] = mapped_column(Integer)
    scored_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    lead_status: Mapped[str] = mapped_column(String(20), default="New")
    notes: Mapped[str] = mapped_column(Text, default="")
    alerted_price: Mapped[int | None] = mapped_column(Integer)

    prices: Mapped[list[PriceHistoryRow]] = relationship(
        back_populates="listing", order_by="PriceHistoryRow.seen_at", cascade="all, delete-orphan"
    )

    @property
    def specs(self) -> str:
        """Drivetrain, fuel and engine from the VIN, for example "AWD, Hybrid, 2.5L 4 cyl"."""
        parts = [
            self.drive_type,
            self.fuel_type if self.fuel_type != "Gasoline" else None,
            self.engine,
        ]
        return ", ".join(p for p in parts if p)

    @property
    def title(self) -> str:
        parts = [str(self.year or ""), self.make or "", self.model or "", self.trim or ""]
        return " ".join(p for p in parts if p).strip() or f"{self.source} {self.source_listing_id}"


class PriceHistoryRow(Base):
    __tablename__ = "price_history"
    __table_args__ = (Index("ix_price_history_listing", "listing_id", "seen_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id", ondelete="CASCADE"))
    price: Mapped[int] = mapped_column(Integer)
    seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    listing: Mapped[ListingRow] = relationship(back_populates="prices")


class RunRow(Base):
    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), default="scrape")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(20), default="running")
    listings_seen: Mapped[int] = mapped_column(Integer, default=0)
    new_listings: Mapped[int] = mapped_column(Integer, default=0)
    price_drops: Mapped[int] = mapped_column(Integer, default=0)
    removed: Mapped[int] = mapped_column(Integer, default=0)
    emails_sent: Mapped[int] = mapped_column(Integer, default=0)
    source_stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)


class NotificationRow(Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_listing", "listing_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20))
    price: Mapped[int | None] = mapped_column(Integer)
    sent_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SearchLogRow(Base):
    """One search on the public car search. No IP, cookie or personal data: only what was asked."""

    __tablename__ = "search_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    model: Mapped[str | None] = mapped_column(String(80))
    price_max: Mapped[int | None] = mapped_column(Integer)
    year_min: Mapped[int | None] = mapped_column(Integer)
    miles_max: Mapped[int | None] = mapped_column(Integer)
    city: Mapped[str | None] = mapped_column(String(80))
    ref: Mapped[str | None] = mapped_column(String(60))
    results: Mapped[int] = mapped_column(Integer, default=0)


class MetaRow(Base):
    __tablename__ = "meta"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


SessionFactory = sessionmaker[OrmSession]


class BuyerLeadRow(Base):
    """A person who asked for help buying a car (or selling or trading one in).

    Only people who contacted us (the public forms), people Aden adds by hand after they reached
    out, and vendor leads that came with consent are stored here. Contact consent is recorded with
    the exact wording shown and the time it was given.
    """

    __tablename__ = "buyer_leads"
    __table_args__ = (
        Index("ix_buyer_leads_status", "status"),
        Index("ix_buyer_leads_created", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    kind: Mapped[str] = mapped_column(String(10), default="buy")  # buy | sell
    source: Mapped[str] = mapped_column(String(20), default="form")  # form | manual | vendor
    source_url: Mapped[str | None] = mapped_column(Text)
    # Where the person came from: utm_source or ?ref= on the link they used (google, craigslist...).
    channel: Mapped[str | None] = mapped_column(String(60))
    # The listing they asked about, when they came from a deal page.
    listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"))
    name: Mapped[str] = mapped_column(String(120), default="")
    email: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40))
    zip: Mapped[str | None] = mapped_column(String(10))
    wanted_make: Mapped[str | None] = mapped_column(String(60))
    wanted_model: Mapped[str | None] = mapped_column(String(80))
    year_min: Mapped[int | None] = mapped_column(Integer)
    mileage_max: Mapped[int | None] = mapped_column(Integer)
    budget_max: Mapped[int | None] = mapped_column(Integer)
    timeline: Mapped[str | None] = mapped_column(String(20))
    has_trade_in: Mapped[bool] = mapped_column(Boolean, default=False)
    trade_vehicle: Mapped[str | None] = mapped_column(String(160))
    trade_mileage: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str] = mapped_column(Text, default="")
    consent_contact: Mapped[bool] = mapped_column(Boolean, default=False)
    consent_text: Mapped[str] = mapped_column(Text, default="")
    consent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(20), default="New")
    notes: Mapped[str] = mapped_column(Text, default="")
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)

    @property
    def wanted(self) -> str:
        parts = [self.wanted_make or "", self.wanted_model or ""]
        text = " ".join(p for p in parts if p).strip()
        return text or "Any car"


class IntentPostRow(Base):
    """A public post where someone says they want to buy (or sell) a car.

    Only what a search engine shows is stored: the link, title, snippet and dates. No names,
    phone numbers or emails. Aden replies on the platform where it was posted.
    """

    __tablename__ = "intent_posts"
    __table_args__ = (
        UniqueConstraint("url", name="uq_intent_url"),
        Index("ix_intent_score", "score"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(800))
    domain: Mapped[str] = mapped_column(String(120))
    title: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    query: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(10), default="buy")  # buy | sell
    model: Mapped[str | None] = mapped_column(String(80))
    budget: Mapped[int | None] = mapped_column(Integer)
    place: Mapped[str | None] = mapped_column(String(80))
    score: Mapped[int] = mapped_column(Integer, default=0)
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="New")
    notes: Mapped[str] = mapped_column(Text, default="")
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("buyer_leads.id"))
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)


def make_engine(database_url: str) -> Engine:
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if url.get_backend_name() == "sqlite" else {}
    return create_engine(database_url, connect_args=connect_args, future=True)


def make_session_factory(engine: Engine) -> SessionFactory:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: SessionFactory) -> Iterator[OrmSession]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def upgrade_db(database_url: str) -> None:
    """Apply Alembic migrations up to head."""
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", "oc_car_leads:migrations")
    cfg.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    url = make_url(database_url)
    if url.get_backend_name() == "sqlite" and url.database not in (None, "", ":memory:"):
        Path(url.database).expanduser().parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(cfg, "head")


def get_meta(session: OrmSession, key: str) -> str | None:
    row = session.get(MetaRow, key)
    return row.value if row else None


def set_meta(session: OrmSession, key: str, value: str) -> None:
    row = session.get(MetaRow, key)
    if row:
        row.value = value
    else:
        session.add(MetaRow(key=key, value=value))
