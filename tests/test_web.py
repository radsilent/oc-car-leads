from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from oc_car_leads.config import AppConfig
from oc_car_leads.db import ListingRow, SessionFactory, session_scope
from oc_car_leads.pipeline import run_scrape, score_all, upsert_listings
from oc_car_leads.web import create_app, price_chart_svg
from tests.conftest import NOW, make_client, site_handler
from tests.test_pipeline import raw


def _client(cfg: AppConfig, factory: SessionFactory) -> TestClient:
    return TestClient(create_app(cfg, factory))


def test_leads_page_lists_scored_leads(cfg: AppConfig, factory: SessionFactory) -> None:
    run_scrape(cfg, factory, client=make_client(site_handler), now=NOW)
    page = _client(cfg, factory).get("/", params={"show_all": "1"})
    assert page.status_code == 200
    assert "RAV4 Hybrid" in page.text and "Run history" in page.text


def test_htmx_filter_returns_only_the_table(cfg: AppConfig, factory: SessionFactory) -> None:
    run_scrape(cfg, factory, client=make_client(site_handler), now=NOW)
    page = _client(cfg, factory).get(
        "/", params={"tier": "HOT"}, headers={"HX-Request": "true", "HX-Target": "leads-table"}
    )
    assert page.status_code == 200
    assert page.text.lstrip().startswith('<div class="card table-wrap" id="leads-table">')


def test_detail_chart_and_status_update(cfg: AppConfig, factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        upsert_listings(s, [raw("1", price=21000)], NOW - timedelta(days=1))
        upsert_listings(s, [raw("1", price=19500)], NOW)
        score_all(s, cfg, NOW)
        listing_id = s.scalars(select(ListingRow)).one().id
    client = _client(cfg, factory)
    detail = client.get(f"/leads/{listing_id}")
    assert detail.status_code == 200 and "<svg" in detail.text and "$19,500" in detail.text
    saved = client.post(
        f"/leads/{listing_id}/status",
        data={"lead_status": "Contacted", "notes": "Called Tuesday"},
        headers={"HX-Request": "true"},
    )
    assert saved.status_code == 200 and "Contacted" in saved.text
    with session_scope(factory) as s:
        row = s.get(ListingRow, listing_id)
        assert row is not None and (row.lead_status, row.notes) == ("Contacted", "Called Tuesday")
    assert (
        client.post(f"/leads/{listing_id}/status", data={"lead_status": "Bogus"}).status_code == 400
    )
    assert client.get("/leads/99999").status_code == 404


def test_runs_and_config_pages_hide_secrets(cfg: AppConfig, factory: SessionFactory) -> None:
    run_scrape(cfg, factory, client=make_client(site_handler), now=NOW)
    client = _client(cfg, factory)
    runs = client.get("/runs")
    assert "blocked" in runs.text and "cargurus" in runs.text
    config = client.get("/config")
    assert config.status_code == 200 and "secret-value" not in config.text
    assert client.get("/healthz").json() == {"status": "ok"}


def test_chart_handles_single_and_flat_series() -> None:
    assert price_chart_svg([]) == ""
    assert "<svg" in price_chart_svg([("a", 100)])
    assert "<svg" in price_chart_svg([("a", 100), ("b", 100)])


def test_dashboard_password(cfg: AppConfig, factory: SessionFactory) -> None:
    locked = cfg.model_copy(
        update={"settings": cfg.settings.model_copy(update={"dashboard_password": "letmein"})}
    )
    client = TestClient(create_app(locked, factory))
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("x", "wrong")).status_code == 401
    assert client.get("/", auth=("x", "letmein")).status_code == 200
    assert client.get("/healthz").status_code == 200
