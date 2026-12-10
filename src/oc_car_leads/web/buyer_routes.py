"""Buyer lead pages: the public request forms and the Buyers section of the dashboard."""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..buyers import (
    SOURCES,
    STATUSES,
    TIMELINES,
    consent_text,
    lead_from_form,
    lead_summary,
    matching_listings,
    notify_new_lead,
    qualify,
    save_lead,
)
from ..config import AppConfig
from ..db import BuyerLeadRow, ListingRow
from ..log import get_logger
from . import csv_response, get_session

log = get_logger(__name__)


def slugify(*parts: str | None) -> str:
    text = "-".join(p for p in parts if p).lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


SessionDep = Annotated[Session, Depends(get_session)]
PageFn = Callable[..., HTMLResponse]

# Simple flood guard for the public forms: at most this many posts per address per hour.
MAX_POSTS_PER_HOUR = 5


class _RateLimiter:
    def __init__(self, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        hits = self.hits[key]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def register_buyer_routes(app: FastAPI, cfg: AppConfig, page: PageFn) -> None:
    limiter = _RateLimiter(MAX_POSTS_PER_HOUR, 3600)
    settings = cfg.settings
    makes = sorted({m.title() for m in cfg.search.makes} | {"Toyota", "Honda", "Lexus"})

    def public(request: Request, name: str, **context: Any) -> HTMLResponse:
        return page(
            request,
            name,
            business=settings.business_name,
            contact=settings.business_contact,
            broker=settings.broker_name,
            broker_phone=settings.broker_phone,
            broker_license=settings.broker_license,
            consent=consent_text(settings),
            timelines=TIMELINES,
            makes=makes,
            **context,
        )

    # Public pages ---------------------------------------------------------------------------

    def _prefill(request: Request, session: Session) -> dict[str, Any]:
        """Form defaults from the link: ?ref= or utm_source, and a listing from a deal page."""
        q = request.query_params
        form: dict[str, Any] = {"channel": q.get("ref") or q.get("utm_source") or ""}
        listing_id = q.get("listing")
        car = (
            session.get(ListingRow, int(listing_id))
            if listing_id and listing_id.isdigit()
            else None
        )
        if car is not None:
            form.update(
                listing_id=car.id,
                wanted_make=car.make or "",
                wanted_model=car.model or "",
                year_min=car.year or "",
                budget_max=(car.price or 0) + 1000 if car.price else "",
                message=f"I'm interested in the {car.title} around ${car.price or 0:,}.",
            )
        for key in ("wanted_make", "wanted_model", "budget_max", "zip"):
            if q.get(key):
                form[key] = q[key]
        return form

    @app.get("/buy", response_class=HTMLResponse)
    def buy_form(request: Request, session: SessionDep) -> HTMLResponse:
        form = _prefill(request, session)
        return public(request, "public_form.html", kind="buy", form=form, errors=[])

    @app.get("/sell", response_class=HTMLResponse)
    def sell_form(request: Request, session: SessionDep) -> HTMLResponse:
        form = _prefill(request, session)
        return public(request, "public_form.html", kind="sell", form=form, errors=[])

    # Public deal pages: local, search-friendly pages built from the live listings. They show
    # facts only (year, model, price, miles, area): no photos, seller names or source links,
    # and every car leads to the request form.

    def _active() -> Any:
        return select(ListingRow).where(
            ListingRow.status == "active",
            ListingRow.duplicate_of_id.is_(None),
            ListingRow.price.is_not(None),
            ListingRow.model.is_not(None),
        )

    def _model_index(session: Session) -> list[dict[str, Any]]:
        rows = session.execute(
            select(ListingRow.make, ListingRow.model, func.count(), func.min(ListingRow.price))
            .where(
                ListingRow.status == "active",
                ListingRow.duplicate_of_id.is_(None),
                ListingRow.price.is_not(None),
                ListingRow.model.is_not(None),
            )
            .group_by(ListingRow.make, ListingRow.model)
            .order_by(func.count().desc())
        ).all()
        return [
            {"make": mk or "", "model": md, "count": n, "from": low, "slug": slugify(mk, md)}
            for mk, md, n, low in rows
        ]

    @app.get("/deals", response_class=HTMLResponse)
    def deals_index(request: Request, session: SessionDep) -> HTMLResponse:
        ref = request.query_params.get("ref") or request.query_params.get("utm_source") or ""
        return public(request, "public_deals_index.html", models=_model_index(session), ref=ref)

    @app.get("/deals/{slug}", response_class=HTMLResponse)
    def deals_model(request: Request, slug: str, session: SessionDep) -> HTMLResponse:
        match = next((m for m in _model_index(session) if m["slug"] == slug), None)
        if match is None:
            raise HTTPException(404, "No cars like that right now")
        cars = session.scalars(
            _active()
            .where(ListingRow.make == match["make"], ListingRow.model == match["model"])
            .order_by(ListingRow.lead_score.desc(), ListingRow.price.asc())
            .limit(24)
        ).all()
        ref = request.query_params.get("ref") or request.query_params.get("utm_source") or ""
        return public(request, "public_deals_model.html", m=match, cars=cars, ref=ref)

    @app.get("/robots.txt", response_class=Response)
    def robots_txt(request: Request) -> Response:
        base = str(request.base_url).rstrip("/")
        body = (
            "User-agent: *\nAllow: /search\nAllow: /deals\nAllow: /buy\nAllow: /sell\n"
            "Allow: /privacy\n"
            f"Disallow: /\nSitemap: {base}/sitemap.xml\n"
        )
        return Response(body, media_type="text/plain")

    @app.get("/sitemap.xml", response_class=Response)
    def sitemap(request: Request, session: SessionDep) -> Response:
        base = str(request.base_url).rstrip("/")
        paths = ["/search", "/deals", "/buy", "/sell"] + [
            f"/deals/{m['slug']}" for m in _model_index(session)
        ]
        urls = "".join(f"<url><loc>{base}{p}</loc></url>" for p in paths)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
        )
        return Response(xml, media_type="application/xml")

    async def _submit(request: Request, kind: str, session: Session) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        if form.get("website"):  # hidden field only bots fill in
            return RedirectResponse("/thanks", status_code=303)
        if not limiter.allow(_client_key(request)):
            raise HTTPException(429, "Too many requests. Please try again later.")
        data = lead_from_form(form, kind)
        errors = data.errors(require_consent=bool(data.phone))
        if errors:
            return public(request, "public_form.html", kind=kind, form=form, errors=errors)
        lead = save_lead(session, data, settings)
        try:
            notify_new_lead(session, cfg, lead)
        except Exception as exc:  # an email problem must never lose the lead
            log.warning("buyer.alert_failed", id=lead.id, error=str(exc))
        return RedirectResponse(f"/thanks?kind={kind}", status_code=303)

    @app.post("/buy", response_model=None)
    async def buy_submit(request: Request, session: SessionDep) -> Response:
        return await _submit(request, "buy", session)

    @app.post("/sell", response_model=None)
    async def sell_submit(request: Request, session: SessionDep) -> Response:
        return await _submit(request, "sell", session)

    @app.get("/thanks", response_class=HTMLResponse)
    def thanks(request: Request, kind: str = "buy") -> HTMLResponse:
        return public(request, "public_thanks.html", kind=kind)

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request) -> HTMLResponse:
        return public(request, "public_privacy.html")

    from .search_routes import register_search_routes

    register_search_routes(app, cfg, page, public)

    # Dashboard ------------------------------------------------------------------------------

    @app.get("/buyers", response_class=HTMLResponse)
    def buyers(
        request: Request,
        session: SessionDep,
        status: str = "",
        kind: str = "",
        source: str = "",
        qualified: str = "",
    ) -> HTMLResponse:
        query = select(BuyerLeadRow)
        if status:
            query = query.where(BuyerLeadRow.status == status)
        if kind:
            query = query.where(BuyerLeadRow.kind == kind)
        if source:
            query = query.where(BuyerLeadRow.source == source)
        rows = session.scalars(query.order_by(BuyerLeadRow.created_at.desc()).limit(500)).all()
        counts = dict(
            session.execute(
                select(BuyerLeadRow.status, func.count()).group_by(BuyerLeadRow.status)
            ).all()
        )
        match_counts = {row.id: len(matching_listings(session, row, limit=50)) for row in rows}
        quals = {row.id: qualify(row, match_counts[row.id]) for row in rows}
        if qualified:
            rows = [r for r in rows if quals[r.id].label == "Qualified"]
        rows = sorted(rows, key=lambda r: (-quals[r.id].score, -r.created_at.timestamp()))
        qualified_count = sum(1 for q in quals.values() if q.label == "Qualified")
        return page(
            request,
            "buyers.html",
            rows=rows,
            counts=counts,
            statuses=STATUSES,
            sources=SOURCES,
            timelines=TIMELINES,
            match_counts=match_counts,
            quals=quals,
            qualified_count=qualified_count,
            filters={"status": status, "kind": kind, "source": source, "qualified": qualified},
            summary=lead_summary,
        )

    @app.get("/buyers.csv")
    def buyers_csv(session: SessionDep) -> Response:
        rows = session.scalars(select(BuyerLeadRow).order_by(BuyerLeadRow.created_at.desc())).all()
        header = [
            "created",
            "kind",
            "status",
            "name",
            "email",
            "phone",
            "zip",
            "wants",
            "budget_max",
            "year_min",
            "mileage_max",
            "timeline",
            "trade_in",
            "channel",
            "source",
            "consent_contact",
            "notes",
        ]
        body = [
            [
                r.created_at.date().isoformat(),
                r.kind,
                r.status,
                r.name or "",
                r.email or "",
                r.phone or "",
                r.zip or "",
                r.wanted,
                r.budget_max or "",
                r.year_min or "",
                r.mileage_max or "",
                r.timeline or "",
                r.trade_vehicle or "",
                r.channel or "",
                r.source,
                "yes" if r.consent_contact else "no",
                r.notes or "",
            ]
            for r in rows
        ]
        return csv_response("buyers.csv", header, body)

    @app.get("/buyers/new", response_class=HTMLResponse)
    def buyer_new(request: Request) -> HTMLResponse:
        return page(
            request,
            "buyer_new.html",
            form={},
            errors=[],
            timelines=TIMELINES,
            makes=makes,
            consent=consent_text(settings),
        )

    @app.post("/buyers/new", response_model=None)
    async def buyer_create(request: Request, session: SessionDep) -> Response:
        form = {k: str(v) for k, v in (await request.form()).items()}
        kind = "sell" if form.get("kind") == "sell" else "buy"
        data = lead_from_form(form, kind, source="manual")
        errors = data.errors(require_consent=False)
        if errors:
            return page(
                request,
                "buyer_new.html",
                form=form,
                errors=errors,
                timelines=TIMELINES,
                makes=makes,
                consent=consent_text(settings),
            )
        lead = save_lead(session, data, settings)
        return RedirectResponse(f"/buyers/{lead.id}", status_code=303)

    @app.get("/buyers/{lead_id}", response_class=HTMLResponse)
    def buyer_detail(request: Request, lead_id: int, session: SessionDep) -> HTMLResponse:
        lead = session.get(BuyerLeadRow, lead_id)
        if lead is None:
            raise HTTPException(404, "Lead not found")
        matches = matching_listings(session, lead, limit=10)
        total = session.scalar(
            select(func.count()).select_from(ListingRow).where(ListingRow.status == "active")
        )
        return page(
            request,
            "buyer.html",
            lead=lead,
            matches=matches,
            statuses=STATUSES,
            timelines=TIMELINES,
            summary=lead_summary(lead),
            total_listings=total or 0,
        )

    @app.post("/buyers/{lead_id}/status", response_model=None)
    def buyer_status(
        request: Request,
        lead_id: int,
        session: SessionDep,
        status: Annotated[str, Form()],
        notes: Annotated[str, Form()] = "",
    ) -> Response:
        if status not in STATUSES:
            raise HTTPException(400, "Unknown status")
        lead = session.get(BuyerLeadRow, lead_id)
        if lead is None:
            raise HTTPException(404, "Lead not found")
        lead.status = status
        lead.notes = notes
        if request.headers.get("HX-Request"):
            return page(request, "_buyer_status_saved.html", status=status)
        return RedirectResponse(f"/buyers/{lead_id}", status_code=303)
