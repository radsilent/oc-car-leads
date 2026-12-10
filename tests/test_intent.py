from datetime import timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select

from oc_car_leads.config import AppConfig
from oc_car_leads.db import IntentPostRow, SessionFactory, session_scope
from oc_car_leads.intent import (
    SearchHit,
    TavilyProvider,
    all_queries,
    canonical_url,
    next_queries,
    notify_intent,
    run_intent,
    score_hit,
)
from oc_car_leads.web import create_app
from tests.conftest import NOW
from tests.test_notify import FakeSender


class FakeProvider:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.queries: list[str] = []

    def search(self, query: str, *, domains: list[str], days: int) -> list[SearchHit]:
        self.queries.append(query)
        return self.hits


HOT = SearchHit(
    url="https://www.reddit.com/r/orangecounty/comments/abc/looking_to_buy_a_rav4/?utm=x",
    title="Looking to buy a used RAV4 in Irvine, budget $25k",
    snippet="First car for my daughter. Which dealer in Orange County should I trust?",
    published_at=NOW - timedelta(days=1),
)
NEWS = SearchHit(
    url="https://example.com/rav4-recall",
    title="Toyota RAV4 recall news",
    snippet="Toyota announced a recall.",
    published_at=NOW - timedelta(days=60),
)


def test_scoring_finds_intent_model_budget_place_and_recency(cfg: AppConfig) -> None:
    result = score_hit(HOT, cfg.file.intent, NOW)
    assert result.kind == "buy"
    assert result.model == "RAV4"
    assert result.budget == 25000
    assert result.place == "Irvine"
    assert result.score >= 80
    assert score_hit(NEWS, cfg.file.intent, NOW).score < 30


def test_queries_rotate_through_every_combination(cfg: AppConfig, factory: SessionFactory) -> None:
    intent = cfg.file.intent.model_copy(
        update={"queries": ["buy {model} {place}"], "models": ["A", "B"], "places": ["X", "Y"]}
    )
    total = all_queries(intent)
    assert len(total) == 4
    small = intent.model_copy(update={"max_queries_per_run": 3})
    with session_scope(factory) as s:
        first = next_queries(s, small)
    with session_scope(factory) as s:
        second = next_queries(s, small)
    assert first == total[:3]
    assert second == [total[3], total[0], total[1]]


def test_run_stores_dedupes_and_alerts(
    cfg: AppConfig, factory: SessionFactory, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    provider = FakeProvider([HOT, HOT, NEWS])
    with session_scope(factory) as s:
        stats = run_intent(s, cfg, provider=provider, now=NOW)
    assert stats.queries == cfg.file.intent.max_queries_per_run
    with session_scope(factory) as s:
        rows = s.scalars(select(IntentPostRow)).all()
        assert len(rows) == 1  # the same post seen again is stored once; the news item scores 0
        assert rows[0].url == canonical_url(HOT.url)
        assert "utm" not in rows[0].url
    sender = FakeSender()
    monkeypatch.setattr("oc_car_leads.notify.build_sender", lambda settings: sender)
    with session_scope(factory) as s:
        assert notify_intent(s, cfg) == 1
        assert notify_intent(s, cfg) == 0  # never twice
    assert "RAV4" in sender.sent[0][2]


def test_tavily_request_shape() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read().decode()
        return httpx.Response(
            200,
            json={"results": [{"url": "https://reddit.com/x", "title": "t", "content": "c",
                               "published_date": "2026-12-09"}]},
        )  # fmt: skip

    provider = TavilyProvider("key123", client=httpx.Client(transport=httpx.MockTransport(handler)))
    hits = provider.search("buy rav4", domains=["reddit.com"], days=14)
    assert seen["auth"] == "Bearer key123"
    assert '"include_domains": ["reddit.com"]' in str(seen["body"]).replace(":[", ": [")
    assert hits[0].published_at is not None and hits[0].published_at.day == 9


def test_people_looking_page(cfg: AppConfig, factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        run_intent(s, cfg, provider=FakeProvider([HOT]), now=NOW)
    client = TestClient(create_app(cfg, factory))
    page = client.get("/intent")
    assert page.status_code == 200
    assert "Looking to buy a used RAV4" in page.text
    assert "no search key yet" in page.text
    with session_scope(factory) as s:
        post_id = s.scalars(select(IntentPostRow.id)).one()
    saved = client.post(
        f"/intent/{post_id}/status", data={"status": "Replied"}, headers={"HX-Request": "1"}
    )
    assert "Saved: Replied" in saved.text


def test_find_page_and_save_by_hand(cfg: AppConfig, factory: SessionFactory) -> None:
    client = TestClient(create_app(cfg, factory))
    page = client.get("/find")
    assert page.status_code == 200 and "craigslist.org/search/waa" in page.text
    saved = client.post(
        "/find",
        data={"url": "https://www.facebook.com/groups/oc/posts/123?ref=x",
              "title": "ISO RAV4", "text": "Looking for a RAV4 in Irvine, budget $25k"},
        follow_redirects=False,
    )  # fmt: skip
    assert saved.status_code == 303 and "added=" in saved.headers["location"]
    again = client.post("/find", data={"url": "https://facebook.com/groups/oc/posts/123"},
                        follow_redirects=False)  # fmt: skip
    assert "already" in again.headers["location"]
    with session_scope(factory) as s:
        row = s.scalars(select(IntentPostRow)).one()
        assert row.model == "RAV4" and row.place == "Irvine" and row.score >= 60
    assert "ISO RAV4" in client.get("/intent").text


def test_posted_contact_becomes_a_call_by_hand_lead(
    cfg: AppConfig, factory: SessionFactory
) -> None:
    from oc_car_leads.db import BuyerLeadRow

    client = TestClient(create_app(cfg, factory))
    form = {"url": "https://orangecounty.craigslist.org/wan/d/want-rav4/1.html",
            "title": "WTB RAV4", "text": "Want to buy a RAV4 in Anaheim under $22k. Call me",
            "name": "Lee", "phone": "714 555 0199"}  # fmt: skip
    refused = client.post("/find", data=form, follow_redirects=False)
    assert "error=" in refused.headers["location"]
    ok = client.post("/find", data={**form, "self_posted": "yes"}, follow_redirects=False)
    assert ok.headers["location"].startswith("/buyers/")
    with session_scope(factory) as s:
        lead = s.scalars(select(BuyerLeadRow)).one()
        assert lead.source == "public post" and not lead.consent_contact
        assert lead.phone == "(714) 555-0199" and "Do Not Call" in lead.notes
        assert s.scalars(select(IntentPostRow)).one().status == "Became a lead"


def test_scripts_page(cfg: AppConfig, factory: SessionFactory) -> None:
    named = cfg.model_copy(update={"settings": cfg.settings.model_copy(
        update={"broker_name": "Aden", "broker_phone": "(949) 555-0100"})})  # fmt: skip
    page = TestClient(create_app(named, factory)).get("/scripts")
    assert page.status_code == 200 and "I&#39;m Aden, an independent car broker" in page.text
    assert "/buy?ref=referral" in page.text and "BROKER_LICENSE" in page.text
