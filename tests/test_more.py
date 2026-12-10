from datetime import timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from oc_car_leads.buyers import lead_from_form, new_matches, notify_new_matches, save_lead
from oc_car_leads.config import AppConfig
from oc_car_leads.db import ListingRow, SessionFactory, session_scope
from oc_car_leads.intent import ExaProvider, NotConfigured, build_provider
from oc_car_leads.pipeline import score_all, upsert_listings
from oc_car_leads.vin import details_from_result, enrich_vins
from oc_car_leads.web import create_app
from tests.conftest import NOW
from tests.test_notify import FakeSender
from tests.test_pipeline import raw

BUYER = {
    "name": "Dana",
    "email": "dana@example.com",
    "wanted_make": "Toyota",
    "wanted_model": "RAV4",
    "budget_max": "30000",
}


def _buyer(factory: SessionFactory, cfg: AppConfig) -> int:
    with session_scope(factory) as s:
        lead = save_lead(s, lead_from_form(BUYER, "buy", "manual"), cfg.settings)
        lead.created_at = NOW - timedelta(days=1)
        return lead.id


def test_new_car_for_an_open_buyer_is_emailed_once(
    cfg: AppConfig, factory: SessionFactory, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    with session_scope(factory) as s:  # an older car Dana already heard about
        upsert_listings(s, [raw("old", model="RAV4", price=25000)], NOW - timedelta(days=5))
    _buyer(factory, cfg)
    with session_scope(factory) as s:
        upsert_listings(
            s,
            [raw("new", model="RAV4", price=26000), raw("pricey", model="RAV4", price=45000)],
            NOW,
        )
        score_all(s, cfg, NOW)
    with session_scope(factory) as s:
        found = new_matches(s)
        assert [[car.source_listing_id for car in cars] for _, cars in found] == [["new"]]
    sender = FakeSender()
    monkeypatch.setattr("oc_car_leads.notify.build_sender", lambda settings: sender)
    with session_scope(factory) as s:
        assert notify_new_matches(s, cfg) == 1
    with session_scope(factory) as s:
        assert notify_new_matches(s, cfg) == 0
    assert "Dana" in sender.sent[0][2] and sender.sent[0][0] == "1 new car for 1 of your buyers"


def test_csv_downloads(cfg: AppConfig, factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        save_lead(s, lead_from_form({**BUYER, "name": "=cmd()"}, "buy", "manual"), cfg.settings)
    client = TestClient(create_app(cfg, factory))
    buyers = client.get("/buyers.csv")
    assert buyers.status_code == 200 and buyers.headers["content-type"].startswith("text/csv")
    assert "dana@example.com" in buyers.text and "'=cmd()" in buyers.text
    assert client.get("/intent.csv").text.startswith("score,")


def test_provider_choice(cfg: AppConfig) -> None:
    try:
        build_provider(cfg)
        raise AssertionError("expected NotConfigured")
    except NotConfigured:
        pass
    exa = cfg.model_copy(update={"settings": cfg.settings.model_copy(update={"exa_api_key": "k"})})
    assert isinstance(build_provider(exa), ExaProvider)


def test_exa_request_shape() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["x-api-key"]
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://reddit.com/r/oc/x",
                        "title": "Want a Tacoma",
                        "publishedDate": "2026-12-08T10:00:00.000Z",
                        "highlights": ["Looking to buy a Tacoma in Irvine"],
                    }
                ]
            },
        )

    hits = ExaProvider("k", httpx.Client(transport=httpx.MockTransport(handler))).search(
        "tacoma irvine", domains=["reddit.com"], days=14
    )
    assert seen["key"] == "k" and "includeDomains" in str(seen["body"])
    assert hits[0].snippet.startswith("Looking to buy") and hits[0].published_at is not None


def test_vin_details() -> None:
    hybrid = details_from_result(
        {
            "DriveType": "AWD/All-Wheel Drive",
            "FuelTypePrimary": "Gasoline",
            "ElectrificationLevel": "Strong HEV (Hybrid Electric Vehicle)",
            "DisplacementL": "2.5",
            "EngineCylinders": "4",
            "BodyClass": "Sport Utility Vehicle [SUV]/Multipurpose Vehicle [MPV]",
            "Trim": "L/LE/XLE",
        }
    )
    assert hybrid == {
        "drive_type": "AWD",
        "body_class": "Sport Utility Vehicle",
        "fuel_type": "Hybrid",
        "engine": "2.5L 4 cyl",
        "trim": None,
    }


def test_enrich_vins_updates_listings(cfg: AppConfig, factory: SessionFactory) -> None:
    vin = "2T3W1RFV8MC100000"
    with session_scope(factory) as s:
        upsert_listings(s, [raw("a", vin=vin, trim=None)], NOW)

    def handler(request: httpx.Request) -> httpx.Response:
        assert vin in request.read().decode()
        return httpx.Response(
            200,
            json={
                "Results": [
                    {
                        "VIN": vin,
                        "DriveType": "4x2",
                        "FuelTypePrimary": "Gasoline",
                        "DisplacementL": "2.5",
                        "EngineCylinders": "4",
                        "BodyClass": "Sport Utility Vehicle [SUV]",
                        "Trim": "XLE",
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with session_scope(factory) as s:
        assert enrich_vins(s, cfg, client=client, now=NOW) == 1
    with session_scope(factory) as s:
        row = s.scalars(select(ListingRow)).one()
        assert row.trim == "XLE" and row.specs == "2WD, 2.5L 4 cyl" and row.vin_decoded_at
        assert enrich_vins(s, cfg, client=client, now=NOW) == 0  # not decoded twice


def test_qualification_and_qualified_filter(cfg: AppConfig, factory: SessionFactory) -> None:
    from oc_car_leads.buyers import qualify

    ready = {**BUYER, "phone": "949-555-0142", "consent": "yes", "timeline": "now"}
    with session_scope(factory) as s:
        upsert_listings(s, [raw("r", model="RAV4", price=24000)], NOW)
        hot = save_lead(s, lead_from_form(ready, "buy", "form"), cfg.settings)
        early = save_lead(
            s,
            lead_from_form({"name": "Sam", "email": "s@example.com"}, "buy", "form"),
            cfg.settings,
        )
        assert qualify(hot, 1).label == "Qualified" and qualify(hot, 1).score >= 60
        assert qualify(early, 0).label == "Early"
    client = TestClient(create_app(cfg, factory))
    page = client.get("/buyers", params={"qualified": "1"})
    assert "Dana" in page.text and "Sam" not in page.text and "1</strong> Qualified" in page.text
