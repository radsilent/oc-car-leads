"""Buyer leads: people who asked for help buying, selling or trading in a car.

Leads come only from people who reached out: the public forms, people added by hand after they
contacted Aden, or vendor files that carry the buyer's consent. Nothing here collects contact
details from third-party sites.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import AppConfig, Settings
from .db import BuyerLeadRow, ListingRow, utcnow
from .log import get_logger

log = get_logger(__name__)

STATUSES = ["New", "Contacted", "Working", "Won", "Lost", "Do not contact"]
SOURCES = ["form", "manual", "public post", "vendor"]

POSTED_CONTACT_NOTE = (
    "Contact details posted publicly by this person in their own want-to-buy post. Call by hand "
    "about their request only; check the Do Not Call list (donotcall.gov) first, and do not text "
    "until they agree."
)
TIMELINES = {
    "now": "Ready now",
    "30d": "Within 30 days",
    "90d": "Within 3 months",
    "browsing": "Just looking",
}
TIMELINE_RANK = {"now": 0, "30d": 1, "90d": 2, "browsing": 3}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def consent_text(settings: Settings) -> str:
    """The exact wording shown next to the consent checkbox. It is stored with every lead."""
    return (
        f"I agree that {settings.business_name} may contact me by phone, text message or email "
        "about my car search, including by automated means. Consent is not a condition of any "
        "purchase. Message and data rates may apply. I can opt out at any time by replying STOP "
        "or asking to be removed."
    )


def clean_phone(value: str | None) -> str | None:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return None
    return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"


def clean_int(value: Any) -> int | None:
    digits = re.sub(r"[^\d]", "", str(value or ""))
    return int(digits) if digits else None


def clean_text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


@dataclass
class LeadInput:
    kind: str = "buy"
    source: str = "form"
    source_url: str | None = None
    channel: str | None = None
    listing_id: int | None = None
    name: str = ""
    email: str | None = None
    phone: str | None = None
    zip: str | None = None
    wanted_make: str | None = None
    wanted_model: str | None = None
    year_min: int | None = None
    mileage_max: int | None = None
    budget_max: int | None = None
    timeline: str | None = None
    has_trade_in: bool = False
    trade_vehicle: str | None = None
    trade_mileage: int | None = None
    message: str = ""
    consent_contact: bool = False

    def errors(self, *, require_consent: bool) -> list[str]:
        problems = []
        if not self.name:
            problems.append("Please enter your name.")
        if not self.email and not self.phone:
            problems.append("Please enter an email address or a phone number.")
        if self.email and not EMAIL_RE.match(self.email):
            problems.append("That email address does not look right.")
        if require_consent and not self.consent_contact:
            problems.append("Please tick the box so we are allowed to contact you.")
        if self.kind not in ("buy", "sell"):
            problems.append("Unknown request type.")
        return problems


def lead_from_form(form: dict[str, Any], kind: str, source: str = "form") -> LeadInput:
    raw_phone = clean_text(form.get("phone"), 40)
    return LeadInput(
        kind=kind,
        source=source,
        source_url=clean_text(form.get("source_url"), 500) or None,
        channel=re.sub(r"[^a-z0-9_.-]", "", clean_text(form.get("channel"), 60).lower()) or None,
        listing_id=clean_int(form.get("listing_id")),
        name=clean_text(form.get("name"), 120),
        email=clean_text(form.get("email"), 200).lower() or None,
        phone=clean_phone(raw_phone) or (raw_phone or None),
        zip=(clean_text(form.get("zip"), 10) or None),
        wanted_make=clean_text(form.get("wanted_make"), 60) or None,
        wanted_model=clean_text(form.get("wanted_model"), 80) or None,
        year_min=clean_int(form.get("year_min")),
        mileage_max=clean_int(form.get("mileage_max")),
        budget_max=clean_int(form.get("budget_max")),
        timeline=form.get("timeline") if form.get("timeline") in TIMELINES else None,
        has_trade_in=kind == "sell" or form.get("has_trade_in") in ("on", "yes", "true", "1"),
        trade_vehicle=clean_text(form.get("trade_vehicle"), 160) or None,
        trade_mileage=clean_int(form.get("trade_mileage")),
        message=clean_text(form.get("message"), 2000),
        consent_contact=form.get("consent") in ("on", "yes", "true", "1"),
    )


def save_lead(
    session: Session, data: LeadInput, settings: Settings, now: datetime | None = None
) -> BuyerLeadRow:
    now = now or utcnow()
    row = BuyerLeadRow(
        created_at=now,
        kind=data.kind,
        source=data.source,
        source_url=data.source_url,
        channel=data.channel,
        listing_id=data.listing_id,
        name=data.name,
        email=data.email,
        phone=data.phone,
        zip=data.zip,
        wanted_make=data.wanted_make,
        wanted_model=data.wanted_model,
        year_min=data.year_min,
        mileage_max=data.mileage_max,
        budget_max=data.budget_max,
        timeline=data.timeline,
        has_trade_in=data.has_trade_in,
        trade_vehicle=data.trade_vehicle,
        trade_mileage=data.trade_mileage,
        message=data.message,
        consent_contact=data.consent_contact,
        consent_text=consent_text(settings) if data.consent_contact else "",
        consent_at=now if data.consent_contact else None,
        status="New",
        notes="",
        alerted=False,
    )
    session.add(row)
    session.flush()
    log.info("buyer.saved", id=row.id, kind=row.kind, source=row.source)
    return row


def matching_listings(session: Session, lead: BuyerLeadRow, limit: int = 5) -> list[ListingRow]:
    """Active listings that fit what the buyer asked for, best deals first."""
    if lead.kind != "buy":
        return []
    query = select(ListingRow).where(
        ListingRow.status == "active", ListingRow.duplicate_of_id.is_(None)
    )
    if lead.wanted_make:
        query = query.where(ListingRow.make.ilike(lead.wanted_make))
    if lead.wanted_model:
        query = query.where(ListingRow.model.ilike(f"{lead.wanted_model}%"))
    if lead.budget_max:
        query = query.where(ListingRow.price <= lead.budget_max)
    if lead.year_min:
        query = query.where(ListingRow.year >= lead.year_min)
    if lead.mileage_max:
        query = query.where(ListingRow.mileage <= lead.mileage_max)
    query = query.where(ListingRow.price.is_not(None)).order_by(
        ListingRow.lead_score.desc(), ListingRow.price.asc()
    )
    return list(session.scalars(query.limit(limit)).all())


# Vendor files: one row per person. Column names are matched loosely (case, spaces, dashes).
VENDOR_COLUMNS = {
    "name": ("name", "full_name", "fullname", "first_name"),
    "email": ("email", "email_address"),
    "phone": ("phone", "phone_number", "mobile", "cell"),
    "zip": ("zip", "zipcode", "zip_code", "postal_code"),
    "wanted_make": ("make", "wanted_make", "vehicle_make"),
    "wanted_model": ("model", "wanted_model", "vehicle_model"),
    "budget_max": ("budget", "budget_max", "max_price", "price_max"),
    "timeline": ("timeline", "timeframe"),
    "message": ("notes", "message", "comments"),
    "consent": ("consent", "tcpa_consent", "opt_in", "optin"),
}


def _norm(header: str) -> str:
    return re.sub(r"[\s\-]+", "_", header.strip().lower())


def read_vendor_rows(path: Path) -> Iterable[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        headers = {_norm(h): h for h in (reader.fieldnames or [])}
        for row in reader:
            out: dict[str, str] = {}
            for field, names in VENDOR_COLUMNS.items():
                for name in names:
                    if name in headers and row.get(headers[name]):
                        out[field] = row[headers[name]]
                        break
            yield out


def import_vendor_file(
    session: Session, path: Path, settings: Settings, *, consent_confirmed: bool
) -> tuple[int, int, list[str]]:
    """Import a purchased lead file. Rows without consent are kept but marked Do not contact.

    Returns (imported, skipped, messages).
    """
    imported, skipped, messages = 0, 0, []
    existing_emails = {e for e in session.scalars(select(BuyerLeadRow.email)) if e}
    existing_phones = {p for p in session.scalars(select(BuyerLeadRow.phone)) if p}
    for number, raw in enumerate(read_vendor_rows(path), start=2):
        consent_value = str(raw.pop("consent", "")).strip().lower()
        row_consent = consent_value in ("yes", "y", "true", "1", "on") or consent_confirmed
        raw["consent"] = "on" if row_consent else ""
        data = lead_from_form(raw, "buy", source="vendor")
        problems = data.errors(require_consent=False)
        if problems:
            skipped += 1
            messages.append(f"Row {number}: {' '.join(problems)}")
            continue
        if (data.email and data.email in existing_emails) or (
            data.phone and data.phone in existing_phones
        ):
            skipped += 1
            messages.append(f"Row {number}: already in the list, skipped.")
            continue
        lead = save_lead(session, data, settings)
        if not row_consent:
            lead.status = "Do not contact"
            lead.notes = "Imported without proof of consent. Do not call or text."
        if data.email:
            existing_emails.add(data.email)
        if data.phone:
            existing_phones.add(data.phone)
        imported += 1
    return imported, skipped, messages


def lead_summary(lead: BuyerLeadRow) -> str:
    if lead.kind == "sell":
        what = lead.trade_vehicle or "a car"
        return f"{lead.name} wants to sell or trade in {what}"
    budget = f" under ${lead.budget_max:,}" if lead.budget_max else ""
    when = f", {TIMELINES[lead.timeline].lower()}" if lead.timeline in TIMELINES else ""
    return f"{lead.name} wants {lead.wanted}{budget}{when}"


def notify_new_lead(session: Session, cfg: AppConfig, lead: BuyerLeadRow) -> bool:
    """Email the new lead with its best matches. Returns False when email is not set up."""
    from .notify import NotConfigured, build_sender, render

    try:
        sender = build_sender(cfg.settings)
    except NotConfigured as exc:
        log.info("buyer.alert_skipped", reason=str(exc))
        return False
    matches = matching_listings(session, lead)
    html, text = render(
        "buyer",
        lead=lead,
        summary=lead_summary(lead),
        timeline=TIMELINES.get(lead.timeline or "", ""),
        matches=matches,
        dashboard_url=cfg.settings.dashboard_url.rstrip("/"),
    )
    sender.send(f"New lead: {lead_summary(lead)}", html, text, cfg.settings.recipients)
    lead.alerted = True
    return True


OPEN_STATUSES = ("New", "Contacted", "Working")


def new_matches(
    session: Session, limit_per_lead: int = 10
) -> list[tuple[BuyerLeadRow, list[ListingRow]]]:
    """Cars that appeared since a buyer asked and that nobody has told Aden about yet."""
    from .db import NotificationRow

    found: list[tuple[BuyerLeadRow, list[ListingRow]]] = []
    leads = session.scalars(
        select(BuyerLeadRow)
        .where(BuyerLeadRow.kind == "buy", BuyerLeadRow.status.in_(OPEN_STATUSES))
        .order_by(BuyerLeadRow.created_at)
    ).all()
    for lead in leads:
        kind = f"match:{lead.id}"
        sent = set(
            session.scalars(
                select(NotificationRow.listing_id).where(NotificationRow.kind == kind)
            ).all()
        )
        fresh = [
            car
            for car in matching_listings(session, lead, limit=50)
            if car.id not in sent and car.first_seen >= lead.created_at
        ][:limit_per_lead]
        if fresh:
            found.append((lead, fresh))
    return found


def notify_new_matches(session: Session, cfg: AppConfig) -> int:
    """One email listing new cars for each open buyer. Returns how many cars were included."""
    from .db import NotificationRow
    from .notify import NotConfigured, build_sender, render

    found = new_matches(session)
    if not found:
        return 0
    try:
        sender = build_sender(cfg.settings)
    except NotConfigured as exc:
        log.info("matches.alert_skipped", reason=str(exc))
        return 0
    html, text = render(
        "matches",
        found=found,
        summary=lead_summary,
        dashboard_url=cfg.settings.dashboard_url.rstrip("/"),
    )
    total = sum(len(cars) for _, cars in found)
    subject = f"{total} new car{'s' if total != 1 else ''} for {len(found)} of your buyers"
    sender.send(subject, html, text, cfg.settings.recipients)
    for lead, cars in found:
        for car in cars:
            session.add(
                NotificationRow(listing_id=car.id, kind=f"match:{lead.id}", price=car.price)
            )
    return total


@dataclass
class Qualification:
    score: int
    label: str  # Qualified | Warm | Early
    reasons: list[str]


def qualify(lead: BuyerLeadRow, match_count: int) -> Qualification:
    """How ready and reachable a buyer is: timeline, budget, what they want, contact, matches."""
    score = 0
    reasons: list[str] = []
    timeline_points = {"now": 30, "30d": 20, "90d": 8}
    if lead.timeline in timeline_points:
        score += timeline_points[lead.timeline]
        reasons.append(TIMELINES[lead.timeline])
    if lead.budget_max:
        score += 15
        reasons.append(f"Budget ${lead.budget_max:,}")
    if lead.wanted_model:
        score += 10
        reasons.append(f"Knows the model ({lead.wanted_model})")
    if lead.phone and lead.consent_contact:
        score += 20
        reasons.append("Can call or text")
    elif lead.phone:
        score += 10
        reasons.append("Phone they posted (call by hand, no texts)")
    elif lead.email:
        score += 10
        reasons.append("Email only")
    if lead.kind == "buy" and match_count:
        score += 15
        reasons.append(f"{match_count} car{'s' if match_count != 1 else ''} fit now")
    if lead.has_trade_in:
        score += 10
        reasons.append("Has a trade-in")
    if lead.kind == "sell":
        score += 10
        reasons.append("Selling or trading in")
    label = "Qualified" if score >= 60 else "Warm" if score >= 35 else "Early"
    return Qualification(min(score, 100), label, reasons)
