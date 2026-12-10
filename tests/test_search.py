from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from oc_car_leads.config import AppConfig
from oc_car_leads.db import ListingRow, SearchLogRow, session_scope, utcnow
from oc_car_leads.web import create_app


def _car(s, model: str, price: int, city: str, miles: int, year: int) -> None:  # type: ignore[no-untyped-def]
    now = utcnow()
    s.add(
        ListingRow(
            source="cargurus", source_listing_id=f"{model}{price}", url="https://example.com",
            make="Toyota", model=model, year=year, price=price, mileage=miles, city=city,
            status="active", first_seen=now, last_seen=now,
        )
    )  # fmt: skip


def test_search_filters_logs_and_links_alerts(cfg: AppConfig, factory) -> None:  # type: ignore[no-untyped-def]
    with session_scope(factory) as s:
        _car(s, "RAV4", 24000, "Irvine", 40000, 2020)
        _car(s, "RAV4", 31000, "Anaheim", 20000, 2022)
        _car(s, "Camry", 19000, "Irvine", 50000, 2019)
    client = TestClient(create_app(cfg, factory))
    page = client.get("/search", params={"model": "RAV4", "price_max": "25000", "ref": "fb"})
    assert page.status_code == 200
    assert "1 car found" in page.text and "$24,000" in page.text and "$31,000" not in page.text
    assert (
        "/buy?wanted_make=Toyota&amp;wanted_model=RAV4&amp;budget_max=25000&amp;ref=fb" in page.text
    )
    assert client.get("/search").status_code == 200  # no filters: not logged
    with session_scope(factory) as s:
        logs = s.scalars(select(SearchLogRow)).all()
        assert len(logs) == 1 and logs[0].model == "RAV4" and logs[0].results == 1
        assert logs[0].ref == "fb"
    demand = client.get("/demand")
    assert demand.status_code == 200 and "RAV4" in demand.text and "$25,000" in demand.text
