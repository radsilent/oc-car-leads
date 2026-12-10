from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from oc_car_leads.buyers import (
    clean_phone,
    import_vendor_file,
    lead_from_form,
    lead_summary,
    matching_listings,
    notify_new_lead,
    save_lead,
)
from oc_car_leads.config import AppConfig
from oc_car_leads.db import BuyerLeadRow, SessionFactory, session_scope
from oc_car_leads.pipeline import score_all, upsert_listings
from oc_car_leads.web import create_app
from tests.conftest import NOW
from tests.test_notify import FakeSender
from tests.test_pipeline import raw

FORM = {
    "name": "Sam Buyer", "email": "Sam@Example.com", "phone": "1 (949) 555-0142", "zip": "92677",
    "wanted_make": "Toyota", "wanted_model": "RAV4", "budget_max": "$28,000", "timeline": "30d",
    "consent": "on", "channel": "Craigslist!",
}  # fmt: skip


def _cars(factory: SessionFactory, cfg: AppConfig) -> None:
    with session_scope(factory) as s:
        upsert_listings(
            s,
            [
                raw("r1", model="RAV4", price=26000, year=2021),
                raw("r2", model="RAV4 Hybrid", price=27500, year=2022),
                raw("r3", model="RAV4", price=31000, year=2023),
                raw("c1", model="Camry", price=20000),
            ],
            NOW - timedelta(days=2),
        )
        score_all(s, cfg, NOW)


def test_form_cleaning() -> None:
    data = lead_from_form(FORM, "buy")
    assert data.email == "sam@example.com" and data.phone == "(949) 555-0142"
    assert data.budget_max == 28000 and data.channel == "craigslist"
    assert data.errors(require_consent=True) == []
    assert clean_phone("555") is None


def test_validation_requires_contact_and_consent_for_phone() -> None:
    data = lead_from_form({"name": "X", "phone": "9495550142"}, "buy")
    assert any("tick the box" in e for e in data.errors(require_consent=True))
    assert any(
        "email address or a phone" in e
        for e in lead_from_form({"name": "X"}, "buy").errors(require_consent=False)
    )


def test_matching_respects_model_and_budget(cfg: AppConfig, factory: SessionFactory) -> None:
    _cars(factory, cfg)
    with session_scope(factory) as s:
        lead = save_lead(s, lead_from_form(FORM, "buy"), cfg.settings, NOW)
        models = sorted(car.model or "" for car in matching_listings(s, lead))
        assert models == ["RAV4", "RAV4 Hybrid"]
        assert lead.consent_at == NOW and "automated means" in lead.consent_text
        assert lead_summary(lead) == "Sam Buyer wants Toyota RAV4 under $28,000, within 30 days"


def test_alert_email_lists_matches(cfg: AppConfig, factory: SessionFactory, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _cars(factory, cfg)
    sender = FakeSender()
    monkeypatch.setattr("oc_car_leads.notify.build_sender", lambda settings: sender)
    with session_scope(factory) as s:
        lead = save_lead(s, lead_from_form(FORM, "buy"), cfg.settings, NOW)
        assert notify_new_lead(s, cfg, lead) is True and lead.alerted
    subject, html, text, _ = sender.sent[0]
    assert subject.startswith("New lead: Sam Buyer wants Toyota RAV4")
    assert "Cars that fit right now" in html and "(949) 555-0142" in text


def test_vendor_import(cfg: AppConfig, factory: SessionFactory, tmp_path: Path) -> None:
    csv_path = tmp_path / "vendor.csv"
    csv_path.write_text(
        "Full Name,Email Address,Phone Number,Zip Code,Vehicle Model,Max Price,Opt-In\n"
        "Ann One,ann@example.com,9495550101,92618,Camry,25000,yes\n"
        "Bob Two,bob@example.com,9495550102,92660,Tacoma,40000,no\n"
        "Ann Again,ann@example.com,,,,,yes\n"
        ",,,,,,\n"
    )
    with session_scope(factory) as s:
        imported, skipped, _messages = import_vendor_file(
            s, csv_path, cfg.settings, consent_confirmed=False
        )
    assert (imported, skipped) == (2, 2)
    with session_scope(factory) as s:
        rows = {r.name: r for r in s.scalars(select(BuyerLeadRow))}
        assert rows["Ann One"].consent_contact and rows["Ann One"].status == "New"
        assert rows["Bob Two"].status == "Do not contact" and not rows["Bob Two"].consent_contact


def test_public_form_flow(cfg: AppConfig, factory: SessionFactory) -> None:
    _cars(factory, cfg)
    locked = cfg.model_copy(
        update={"settings": cfg.settings.model_copy(update={"dashboard_password": "pw"})}
    )
    client = TestClient(create_app(locked, factory))
    # Public pages need no password; the dashboard does.
    assert client.get("/deals").status_code == 200
    page = client.get("/deals/toyota-rav4", params={"ref": "google"})
    assert page.status_code == 200 and "I want this one" in page.text and "ref=google" in page.text
    assert client.get("/buyers").status_code == 401
    assert "Sitemap:" in client.get("/robots.txt").text
    assert "/deals/toyota-camry" in client.get("/sitemap.xml").text
    with session_scope(factory) as s:
        car_id = s.scalars(select(BuyerLeadRow.id)).first()
    form = client.get("/buy", params={"listing": "1", "ref": "google"})
    assert "I&#39;m interested in the" in form.text or "interested in the" in form.text
    # Missing consent with a phone number: form comes back with an error.
    bad = client.post("/buy", data={**FORM, "consent": ""}, follow_redirects=False)
    assert bad.status_code == 200 and "tick the box" in bad.text
    ok = client.post("/buy", data=FORM, follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"].startswith("/thanks")
    # Bots that fill the hidden field are dropped silently.
    client.post("/buy", data={**FORM, "website": "spam"}, follow_redirects=False)
    sell = client.post(
        "/sell",
        data={"name": "Cy", "email": "cy@example.com", "trade_vehicle": "2018 Camry"},
        follow_redirects=False,
    )
    assert sell.status_code == 303
    with session_scope(factory) as s:
        leads = s.scalars(select(BuyerLeadRow).order_by(BuyerLeadRow.id)).all()
        assert [(lead.kind, lead.channel) for lead in leads] == [
            ("buy", "craigslist"),
            ("sell", None),
        ]
        lead_id = leads[0].id
    auth = ("x", "pw")
    listing = client.get("/buyers", auth=auth)
    assert (
        listing.status_code == 200 and "Sam Buyer" in listing.text and "?ref=google" in listing.text
    )
    detail = client.get(f"/buyers/{lead_id}", auth=auth)
    assert "Cars that fit" in detail.text and "RAV4" in detail.text
    saved = client.post(
        f"/buyers/{lead_id}/status",
        data={"status": "Contacted", "notes": "Texted"},
        headers={"HX-Request": "true"},
        auth=auth,
    )
    assert "Contacted" in saved.text
    manual = client.post(
        "/buyers/new",
        data={"kind": "buy", "name": "Dee", "email": "dee@example.com",
              "source_url": "https://www.reddit.com/r/example/post", "channel": "reddit"},
        auth=auth, follow_redirects=False,
    )  # fmt: skip
    assert manual.status_code == 303
    assert car_id is None


def test_public_form_rate_limit(cfg: AppConfig, factory: SessionFactory) -> None:
    client = TestClient(create_app(cfg, factory))
    codes = [
        client.post(
            "/buy", data={**FORM, "email": f"p{i}@example.com"}, follow_redirects=False
        ).status_code
        for i in range(7)
    ]
    assert codes[:5] == [303] * 5 and codes[5] == 429
