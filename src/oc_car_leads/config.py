"""Configuration: non-secret settings from config.yaml, secrets from the environment (.env)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Condition = Literal["new", "used", "cpo"]
Tier = Literal["HOT", "WARM", "WATCH"]


def _default_conditions() -> list[Condition]:
    return ["used", "cpo"]


def _instant_tiers() -> list[Tier]:
    return ["HOT"]


def _digest_tiers() -> list[Tier]:
    return ["HOT", "WARM"]


class RegionConfig(BaseModel):
    name: str = "Orange County, CA"
    zips: list[str] = Field(default_factory=list)
    radius_miles: int = 25

    @field_validator("zips", mode="before")
    @classmethod
    def _zips_as_strings(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [str(z).zfill(5) for z in value]
        return value


class SearchConfig(BaseModel):
    makes: list[str] = Field(default_factory=lambda: ["Toyota"])
    models: list[str] = Field(default_factory=list)
    year_min: int | None = None
    year_max: int | None = None
    mileage_max: int | None = None
    price_min: int | None = None
    price_max: int | None = None
    conditions: list[Condition] = Field(default_factory=_default_conditions)


class SourceConfig(BaseModel):
    enabled: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class FetchConfig(BaseModel):
    user_agent: str = "oc-car-leads/0.1 (personal used-car lead research tool)"
    min_delay_seconds: float = 3.0
    max_delay_seconds: float = 6.0
    timeout_seconds: float = 30.0
    max_retries: int = 3
    max_blocks_per_source: int = 2
    playwright_fallback: bool = False


class ScoringWeights(BaseModel):
    new_listing: float = 20
    price_drop: float = 25
    below_market: float = 35
    great_deal_badge: float = 20
    good_deal_badge: float = 10
    private_seller: float = 10


class TierThresholds(BaseModel):
    hot: int = 70
    warm: int = 45
    watch: int = 25


class ScoringConfig(BaseModel):
    new_listing_hours: float = 24
    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    below_market_pct: float = 7
    below_market_full_pct: float = 20
    price_drop_full_pct: float = 10
    min_comparables: int = 3
    year_window: int = 1
    mileage_band: int = 20000
    tiers: TierThresholds = Field(default_factory=TierThresholds)
    removed_after_hours: float = 48


class ScheduleConfig(BaseModel):
    scrape_every_hours: float = 2
    digest_time: str = "08:00"
    timezone: str = "America/Los_Angeles"


class NotifyConfig(BaseModel):
    instant_tiers: list[Tier] = Field(default_factory=_instant_tiers)
    digest_tiers: list[Tier] = Field(default_factory=_digest_tiers)


def _intent_domains() -> list[str]:
    return [
        "reddit.com", "nextdoor.com", "facebook.com", "quora.com", "toyotanation.com",
        "tacomaworld.com", "rav4world.com", "t4r.org", "priuschat.com", "bobistheoilguy.com",
    ]  # fmt: skip


def _intent_queries() -> list[str]:
    return [
        "looking to buy a used {model} {place}",
        "{model} buying advice {place}",
        "where to buy a {model} near {place}",
        "first car {model} budget {place}",
        "{model} dealer recommendation {place}",
    ]


def _intent_places() -> list[str]:
    return ["Orange County", "Irvine", "Anaheim", "Santa Ana", "Huntington Beach", "SoCal"]


class IntentConfig(BaseModel):
    """Public buying-intent posts found through a search API (only result snippets are read)."""

    enabled: bool = True
    # auto: Tavily when TAVILY_API_KEY is set, otherwise Exa when EXA_API_KEY is set.
    provider: Literal["auto", "tavily", "exa"] = "auto"
    # {model} and {place} are filled from models and places; one search per combination,
    # rotated so each run uses at most max_queries_per_run of the free monthly quota.
    queries: list[str] = Field(default_factory=_intent_queries)
    models: list[str] = Field(
        default_factory=lambda: ["RAV4", "Camry", "Corolla", "Tacoma", "4Runner", "Highlander"]
    )
    places: list[str] = Field(default_factory=_intent_places)
    domains: list[str] = Field(default_factory=_intent_domains)
    days: int = 14
    max_queries_per_run: int = 10
    runs_per_day: int = 2
    alert_min_score: int = 60


class FileConfig(BaseModel):
    region: RegionConfig = Field(default_factory=RegionConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    sources: dict[str, SourceConfig] = Field(default_factory=dict)
    fetch: FetchConfig = Field(default_factory=FetchConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    intent: IntentConfig = Field(default_factory=IntentConfig)


EmailProvider = Literal["smtp", "resend", "sendgrid"]


class Settings(BaseSettings):
    """Secrets and deployment settings. Read from the environment and from .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///./data/leads.db"
    config_path: str = "config.yaml"
    log_level: str = "INFO"
    log_json: bool = False

    notify_to: str = ""
    email_from: str = ""
    email_provider: EmailProvider = "smtp"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = True
    resend_api_key: str = ""
    sendgrid_api_key: str = ""

    dashboard_url: str = "http://localhost:8000"
    # When set, the dashboard asks for this password (any username) before showing anything.
    dashboard_password: str = ""
    # Shown on the public buyer pages and in the consent wording. Use your own name or business.
    business_name: str = "OC Car Finder"
    # Where people can reach you or ask to be removed (shown on the privacy page).
    business_contact: str = ""
    # Broker mode: shown on the public pages so buyers know who they are dealing with.
    broker_name: str = ""
    broker_phone: str = ""
    # California DMV dealer license number with the auto broker endorsement.
    broker_license: str = ""
    # Free search API key for the buying-intent finder (tavily.com, 1,000 searches a month free).
    tavily_api_key: str = ""
    # Second free option: exa.ai gives monthly free credit with no card.
    exa_api_key: str = ""

    @property
    def recipients(self) -> list[str]:
        return [a.strip() for a in self.notify_to.split(",") if a.strip()]


class AppConfig(BaseModel):
    file: FileConfig
    settings: Settings

    @property
    def region(self) -> RegionConfig:
        return self.file.region

    @property
    def search(self) -> SearchConfig:
        return self.file.search

    @property
    def scoring(self) -> ScoringConfig:
        return self.file.scoring


def load_file_config(path: str | Path) -> FileConfig:
    p = Path(path)
    if not p.exists():
        return FileConfig()
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return FileConfig.model_validate(data)


def load_config(
    config_path: str | Path | None = None, settings: Settings | None = None
) -> AppConfig:
    settings = settings or Settings()
    path = config_path or settings.config_path
    return AppConfig(file=load_file_config(path), settings=settings)
