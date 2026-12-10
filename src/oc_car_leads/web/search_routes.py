"""Public Orange County car search, built on the listings the app already collects.

Shoppers search by model, price, year, miles and city. Each search is counted with no IP,
cookie or personal data, so the dashboard can show what people are looking for. A shopper who
wants alerts or help fills in the normal request form, with consent, and becomes a buyer lead.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..db import ListingRow, SearchLogRow, utcnow
from .buyer_routes import SessionDep

PageFn = Callable[..., HTMLResponse]
PER_PAGE = 30
SORTS = {
    "deal": (ListingRow.lead_score.desc(), ListingRow.price.asc()),
    "price": (ListingRow.price.asc(),),
    "miles": (ListingRow.mileage.asc(),),
    "newest": (ListingRow.year.desc(), ListingRow.price.asc()),
}


def _int(value: str | None) -> int | None:
    digits = "".join(ch for ch in (value or "") if ch.isdigit())
    return int(digits) if digits and len(digits) < 9 else None


def search_cars(session: Session, params: dict[str, Any]) -> tuple[list[ListingRow], int]:
    q = select(ListingRow).where(
        ListingRow.status == "active",
        ListingRow.duplicate_of_id.is_(None),
        ListingRow.price.is_not(None),
        ListingRow.model.is_not(None),
    )
    if params.get("model"):
        q = q.where(func.lower(ListingRow.model) == params["model"].lower())
    if params.get("price_max"):
        q = q.where(ListingRow.price <= params["price_max"])
    if params.get("year_min"):
        q = q.where(ListingRow.year >= params["year_min"])
    if params.get("miles_max"):
        q = q.where(ListingRow.mileage <= params["miles_max"])
    if params.get("city"):
        q = q.where(func.lower(ListingRow.city) == params["city"].lower())
    total = session.scalar(select(func.count()).select_from(q.subquery())) or 0
    order = SORTS.get(params.get("sort") or "deal", SORTS["deal"])
    page = max(1, params.get("page") or 1)
    rows = session.scalars(q.order_by(*order).offset((page - 1) * PER_PAGE).limit(PER_PAGE)).all()
    return list(rows), total


def demand(session: Session, days: int = 7) -> dict[str, Any]:
    """What shoppers searched for lately: top models, budgets and cities. Counts only."""
    since = utcnow() - timedelta(days=days)
    base = select(SearchLogRow).where(SearchLogRow.at >= since)
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0

    def top(col: Any) -> list[tuple[Any, int]]:
        rows = session.execute(
            select(col, func.count())
            .where(SearchLogRow.at >= since, col.is_not(None))
            .group_by(col)
            .order_by(func.count().desc())
            .limit(8)
        ).all()
        return [(value, n) for value, n in rows]

    zero = session.scalar(
        select(func.count()).where(SearchLogRow.at >= since, SearchLogRow.results == 0)
    )
    return {
        "days": days,
        "total": total,
        "models": top(SearchLogRow.model),
        "cities": top(SearchLogRow.city),
        "refs": top(SearchLogRow.ref),
        "budgets": top(SearchLogRow.price_max),
        "no_results": zero or 0,
    }


def register_search_routes(app: FastAPI, cfg: AppConfig, page: PageFn, public: PageFn) -> None:

    def options(session: Session) -> dict[str, list[str]]:
        def distinct(col: Any) -> list[str]:
            return [
                v
                for v in session.scalars(
                    select(col)
                    .where(ListingRow.status == "active", col.is_not(None))
                    .group_by(col)
                    .order_by(func.count().desc())
                ).all()
                if v
            ]

        return {"models": distinct(ListingRow.model), "cities": distinct(ListingRow.city)[:40]}

    @app.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, session: SessionDep) -> HTMLResponse:
        q = request.query_params
        params: dict[str, Any] = {
            "model": (q.get("model") or "").strip()[:80],
            "price_max": _int(q.get("price_max")),
            "year_min": _int(q.get("year_min")),
            "miles_max": _int(q.get("miles_max")),
            "city": (q.get("city") or "").strip()[:80],
            "sort": q.get("sort") if q.get("sort") in SORTS else "deal",
            "page": _int(q.get("page")) or 1,
        }
        ref = (q.get("ref") or q.get("utm_source") or "")[:60]
        cars, total = search_cars(session, params)
        searched = any(params[k] for k in ("model", "price_max", "year_min", "miles_max", "city"))
        if searched and params["page"] == 1:
            session.add(
                SearchLogRow(
                    at=utcnow(),
                    model=params["model"] or None,
                    price_max=params["price_max"],
                    year_min=params["year_min"],
                    miles_max=params["miles_max"],
                    city=params["city"] or None,
                    ref=ref or None,
                    results=total,
                )
            )
        alert = {
            "wanted_make": "Toyota" if params["model"] else "",
            "wanted_model": params["model"],
            "budget_max": params["price_max"] or "",
            "ref": ref or "search",
        }
        alert_url = "/buy?" + urlencode({k: v for k, v in alert.items() if v})
        keep = {k: v for k, v in params.items() if v and k != "page"}
        if ref:
            keep["ref"] = ref
        pages = max(1, -(-total // PER_PAGE))
        return public(
            request,
            "public_search.html",
            cars=cars,
            total=total,
            params=params,
            opts=options(session),
            alert_url=alert_url,
            ref=ref,
            query=urlencode(keep),
            pages=pages,
            sorts=list(SORTS),
        )

    @app.get("/demand", response_class=HTMLResponse)
    def demand_page(request: Request, session: SessionDep) -> HTMLResponse:
        return page(request, "demand.html", d=demand(session, 7), d30=demand(session, 30))
