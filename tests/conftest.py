from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from oc_car_leads.config import AppConfig, FetchConfig, FileConfig, Settings, SourceConfig
from oc_car_leads.db import SessionFactory, make_engine, make_session_factory, upgrade_db
from oc_car_leads.fetch import PoliteClient

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=f"sqlite:///{tmp_path / 'leads.db'}",
        notify_to="buyer@example.com, second@example.com",
        email_from="alerts@example.com",
        smtp_host="smtp.example.com",
        smtp_password="secret-value",
    )


@pytest.fixture
def cfg(settings: Settings) -> AppConfig:
    file = FileConfig.model_validate(
        {
            "region": {"name": "Orange County, CA", "zips": [92618, "92805"], "radius_miles": 25},
            "search": {"makes": ["Toyota"], "conditions": ["used", "cpo"]},
            "sources": {
                "cargurus": SourceConfig(options={"make_ids": {"toyota": "m7"}}).model_dump(),
                "cars_com": SourceConfig().model_dump(),
            },
            "fetch": FetchConfig(
                min_delay_seconds=0, max_delay_seconds=0, max_retries=2
            ).model_dump(),
        }
    )
    return AppConfig(file=file, settings=settings)


@pytest.fixture
def factory(settings: Settings) -> SessionFactory:
    upgrade_db(settings.database_url)
    return make_session_factory(make_engine(settings.database_url))


Handler = Callable[[httpx.Request], httpx.Response]


def make_client(handler: Handler, config: FetchConfig | None = None) -> PoliteClient:
    config = config or FetchConfig(min_delay_seconds=0, max_delay_seconds=0, max_retries=2)
    return PoliteClient(config, transport=httpx.MockTransport(handler), sleep=lambda _s: None)


def site_handler(request: httpx.Request) -> httpx.Response:
    """Fake internet: CarGurus answers, Cars.com blocks us the way Cloudflare does."""
    host = request.url.host
    if host == "www.cargurus.com":
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=fixture_text("cargurus_robots.txt"))
        return httpx.Response(200, text=fixture_text("cargurus_toyota_92618.html"))
    if host == "www.cars.com":
        return httpx.Response(403, text=fixture_text("cloudflare_block.html"))
    return httpx.Response(404)
