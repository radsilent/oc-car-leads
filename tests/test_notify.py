from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from sqlalchemy import select

from oc_car_leads.config import AppConfig, Settings
from oc_car_leads.db import ListingRow, NotificationRow, SessionFactory, session_scope
from oc_car_leads.notify import (
    NotConfigured,
    SmtpSender,
    build_sender,
    notify_digest,
    notify_instant,
    render,
    sample_leads,
    send_test,
)
from oc_car_leads.pipeline import score_all, upsert_listings
from tests.conftest import NOW
from tests.test_pipeline import raw


@dataclass
class FakeSender:
    sent: list[tuple[str, str, str, list[str]]] = field(default_factory=list)

    def send(self, subject: str, html: str, text: str, to: list[str]) -> None:
        self.sent.append((subject, html, text, to))


def _hot_listing(factory: SessionFactory, cfg: AppConfig, price: int = 18000) -> None:
    with session_scope(factory) as s:
        upsert_listings(s, [raw(str(i), price=25000) for i in range(5)], NOW - timedelta(days=3))
        upsert_listings(
            s, [raw("hot", price=price, deal_badge="great", photo_url="https://x.test/p.jpg")], NOW
        )
        score_all(s, cfg, NOW)


def test_templates_render_html_and_text() -> None:
    html, text = render("instant", leads=sample_leads(), dashboard_url="http://d", test=True)
    assert "View the listing" in html and "$24,990" in html and "31,250 mi" in html
    assert "Test email" in text and "https://www.cargurus.com/" in text
    dashes = (chr(0x2014), chr(0x2013))
    assert not any(d in html + text for d in dashes)


def test_instant_batches_and_never_repeats(cfg: AppConfig, factory: SessionFactory) -> None:
    _hot_listing(factory, cfg)
    sender = FakeSender()
    with session_scope(factory) as s:
        assert notify_instant(s, cfg, sender) == 1
    with session_scope(factory) as s:
        assert notify_instant(s, cfg, sender) == 0
        assert s.scalars(select(NotificationRow)).one().kind == "instant"
    subject, html, _text, to = sender.sent[0]
    assert subject.startswith("1 HOT car lead") and to == [
        "buyer@example.com",
        "second@example.com",
    ]
    assert "Great Deal" in html


def test_instant_realerts_after_another_price_drop(cfg: AppConfig, factory: SessionFactory) -> None:
    _hot_listing(factory, cfg)
    sender = FakeSender()
    with session_scope(factory) as s:
        notify_instant(s, cfg, sender)
    with session_scope(factory) as s:
        upsert_listings(s, [raw("hot", price=17000, deal_badge="great")], NOW + timedelta(hours=2))
        score_all(s, cfg, NOW + timedelta(hours=2))
        assert notify_instant(s, cfg, sender) == 1
    assert len(sender.sent) == 2


def test_not_interested_leads_are_not_alerted(cfg: AppConfig, factory: SessionFactory) -> None:
    _hot_listing(factory, cfg)
    with session_scope(factory) as s:
        row = s.scalars(select(ListingRow).where(ListingRow.source_listing_id == "hot")).one()
        row.lead_status = "Not Interested"
    with session_scope(factory) as s:
        assert notify_instant(s, cfg, FakeSender()) == 0


def test_digest_summarises_and_remembers(cfg: AppConfig, factory: SessionFactory) -> None:
    _hot_listing(factory, cfg)
    sender = FakeSender()
    with session_scope(factory) as s:
        notify_digest(s, cfg, sender, now=NOW + timedelta(hours=1))
    subject, html, text, _ = sender.sent[0]
    assert "1 new" in subject and "New leads" in html and "NEW LEADS" in text
    with session_scope(factory) as s:
        notify_digest(s, cfg, sender, now=NOW + timedelta(days=1))
    assert "0 new" in sender.sent[1][0]


def test_send_test_uses_recipients(cfg: AppConfig) -> None:
    sender = FakeSender()
    send_test(cfg, sender)
    assert sender.sent[0][0] == "oc-car-leads test email"


def test_build_sender_reports_missing_settings(settings: Settings) -> None:
    assert isinstance(build_sender(settings), SmtpSender)
    with pytest.raises(NotConfigured, match="NOTIFY_TO"):
        build_sender(settings.model_copy(update={"notify_to": ""}))
    with pytest.raises(NotConfigured, match="RESEND_API_KEY"):
        build_sender(settings.model_copy(update={"email_provider": "resend"}))
