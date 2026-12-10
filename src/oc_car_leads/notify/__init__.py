"""Email alerts: one batched instant email per run for HOT leads, plus a daily digest.

Credentials only ever come from the environment. Nothing here is hardcoded.
A lead is never alerted twice unless its price drops below the last alerted price.
"""

from __future__ import annotations

import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import AppConfig, Settings
from ..db import ListingRow, NotificationRow, PriceHistoryRow, get_meta, set_meta, utcnow
from ..log import get_logger

log = get_logger(__name__)
_TEMPLATES = Path(__file__).parent / "templates"
_env = Environment(
    loader=FileSystemLoader(_TEMPLATES), autoescape=select_autoescape(["html"]), trim_blocks=True
)


class NotConfigured(Exception):
    """Email settings are missing from .env."""


class EmailSender(Protocol):
    def send(self, subject: str, html: str, text: str, to: list[str]) -> None: ...


@dataclass
class SmtpSender:
    host: str
    port: int
    user: str
    password: str
    sender: str
    starttls: bool = True

    def send(self, subject: str, html: str, text: str, to: list[str]) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.sender
        msg["To"] = ", ".join(to)
        msg.set_content(text)
        msg.add_alternative(html, subtype="html")
        with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
            if self.starttls:
                smtp.starttls()
            if self.user:
                smtp.login(self.user, self.password)
            smtp.send_message(msg)


@dataclass
class ResendSender:
    api_key: str
    sender: str

    def send(self, subject: str, html: str, text: str, to: list[str]) -> None:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"from": self.sender, "to": to, "subject": subject, "html": html, "text": text},
            timeout=30,
        )
        response.raise_for_status()


@dataclass
class SendGridSender:
    api_key: str
    sender: str

    def send(self, subject: str, html: str, text: str, to: list[str]) -> None:
        response = httpx.post(
            "https://api.sendgrid.com/v3/mail/send",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "personalizations": [{"to": [{"email": a} for a in to]}],
                "from": {"email": self.sender},
                "subject": subject,
                "content": [
                    {"type": "text/plain", "value": text},
                    {"type": "text/html", "value": html},
                ],
            },
            timeout=30,
        )
        response.raise_for_status()


def build_sender(settings: Settings) -> EmailSender:
    if not settings.recipients:
        raise NotConfigured("NOTIFY_TO is empty in .env")
    sender = settings.email_from or settings.smtp_user
    if not sender:
        raise NotConfigured("set EMAIL_FROM (or SMTP_USER) in .env")
    if settings.email_provider == "resend":
        if not settings.resend_api_key:
            raise NotConfigured("RESEND_API_KEY is empty in .env")
        return ResendSender(settings.resend_api_key, sender)
    if settings.email_provider == "sendgrid":
        if not settings.sendgrid_api_key:
            raise NotConfigured("SENDGRID_API_KEY is empty in .env")
        return SendGridSender(settings.sendgrid_api_key, sender)
    if not settings.smtp_host:
        raise NotConfigured("SMTP_HOST is empty in .env")
    return SmtpSender(
        settings.smtp_host,
        settings.smtp_port,
        settings.smtp_user,
        settings.smtp_password,
        sender,
        settings.smtp_starttls,
    )


# Rendering -------------------------------------------------------------------------------


@dataclass
class LeadView:
    id: int
    title: str
    tier: str | None
    score: int
    price: int | None
    mileage: int | None
    reasons: list[str]
    distance_miles: float | None
    seller_type: str
    seller_name: str | None
    city: str | None
    photo_url: str | None
    url: str
    previous_price: int | None = None

    @classmethod
    def from_row(cls, row: ListingRow, previous_price: int | None = None) -> LeadView:
        return cls(
            id=row.id,
            title=row.title,
            tier=row.lead_tier,
            score=row.lead_score,
            price=row.price,
            mileage=row.mileage,
            reasons=list(row.deal_reasons or []),
            distance_miles=row.distance_miles,
            seller_type=row.seller_type,
            seller_name=row.seller_name,
            city=row.city,
            photo_url=row.photo_url,
            url=row.url,
            previous_price=previous_price,
        )


def render(template: str, **context: object) -> tuple[str, str]:
    html = _env.get_template(f"{template}.html").render(**context)
    text = _env.get_template(f"{template}.txt").render(**context)
    return html, text


def sample_leads() -> list[LeadView]:
    return [
        LeadView(
            id=0,
            title="2021 Toyota RAV4 XLE (sample)",
            tier="HOT",
            score=82,
            price=24990,
            mileage=31250,
            reasons=["New listing (first seen 2h ago)", "11.3% below the median of 9 comparables"],
            distance_miles=6.4,
            seller_type="dealer",
            seller_name="Sample Toyota of Irvine",
            city="Irvine",
            photo_url=None,
            url="https://www.cargurus.com/",
            previous_price=26490,
        )
    ]


# Sending ---------------------------------------------------------------------------------


def _send(sender: EmailSender, settings: Settings, subject: str, html: str, text: str) -> None:
    sender.send(subject, html, text, settings.recipients)
    log.info("email.sent", subject=subject, recipients=len(settings.recipients))


def send_test(cfg: AppConfig, sender: EmailSender | None = None) -> None:
    sender = sender or build_sender(cfg.settings)
    html, text = render(
        "instant", leads=sample_leads(), dashboard_url=cfg.settings.dashboard_url, test=True
    )
    _send(sender, cfg.settings, "oc-car-leads test email", html, text)


def pending_instant(session: Session, cfg: AppConfig) -> list[ListingRow]:
    rows = session.scalars(
        select(ListingRow).where(
            ListingRow.status == "active",
            ListingRow.duplicate_of_id.is_(None),
            ListingRow.lead_tier.in_(cfg.file.notify.instant_tiers),
        )
    ).all()
    out = []
    for row in rows:
        if row.lead_status in ("Not Interested", "Sold/Gone"):
            continue
        # Never re-alert the same lead unless its price has dropped since the last alert.
        if row.alerted_price is None or (row.price is not None and row.price < row.alerted_price):
            out.append(row)
    return sorted(out, key=lambda r: -r.lead_score)


def notify_instant(session: Session, cfg: AppConfig, sender: EmailSender | None = None) -> int:
    rows = pending_instant(session, cfg)
    if not rows:
        return 0
    sender = sender or build_sender(cfg.settings)
    views = [LeadView.from_row(r, r.alerted_price) for r in rows]
    html, text = render(
        "instant", leads=views, dashboard_url=cfg.settings.dashboard_url, test=False
    )
    subject = f"{len(rows)} HOT car lead{'s' if len(rows) != 1 else ''} in {cfg.region.name}"
    _send(sender, cfg.settings, subject, html, text)
    now = utcnow()
    for row in rows:
        row.alerted_price = row.price
        session.add(
            NotificationRow(listing_id=row.id, kind="instant", price=row.price, sent_at=now)
        )
    return 1


def notify_digest(
    session: Session, cfg: AppConfig, sender: EmailSender | None = None, now: datetime | None = None
) -> int:
    now = now or utcnow()
    last = get_meta(session, "last_digest_at")
    since = datetime.fromisoformat(last) if last else datetime(1970, 1, 1, tzinfo=UTC)
    tiers = cfg.file.notify.digest_tiers
    base = select(ListingRow).where(
        ListingRow.status == "active", ListingRow.duplicate_of_id.is_(None)
    )
    new_rows = session.scalars(
        base.where(ListingRow.first_seen > since, ListingRow.lead_tier.in_(tiers))
    ).all()
    dropped_ids = set(
        session.scalars(
            select(PriceHistoryRow.listing_id).where(PriceHistoryRow.seen_at > since)
        ).all()
    )
    drops: list[LeadView] = []
    for row in session.scalars(base.where(ListingRow.id.in_(dropped_ids))).all():
        older = [p.price for p in row.prices if p.seen_at <= since]
        if older and row.price is not None and row.price < older[-1]:
            drops.append(LeadView.from_row(row, older[-1]))
    active = session.scalars(base).all()
    summary = {
        "active": len(active),
        "hot": sum(1 for r in active if r.lead_tier == "HOT"),
        "warm": sum(1 for r in active if r.lead_tier == "WARM"),
        "watch": sum(1 for r in active if r.lead_tier == "WATCH"),
        "new": len(new_rows),
        "drops": len(drops),
    }
    sender = sender or build_sender(cfg.settings)
    local = now.astimezone(ZoneInfo(cfg.file.schedule.timezone))
    html, text = render(
        "digest",
        leads=[LeadView.from_row(r) for r in sorted(new_rows, key=lambda r: -r.lead_score)],
        drops=drops,
        summary=summary,
        region=cfg.region.name,
        date=local.strftime("%A, %B %-d"),
        dashboard_url=cfg.settings.dashboard_url,
    )
    subject = (
        f"Car leads digest {local:%b %-d}: {summary['new']} new, {summary['drops']} price drops"
    )
    _send(sender, cfg.settings, subject, html, text)
    for row in new_rows:
        session.add(NotificationRow(listing_id=row.id, kind="digest", price=row.price, sent_at=now))
    set_meta(session, "last_digest_at", now.isoformat())
    return 1
