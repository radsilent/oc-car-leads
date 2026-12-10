"""Dashboard: FastAPI + Jinja2 + HTMX. No frontend build step."""

from __future__ import annotations

import base64
import secrets
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Annotated, Any

import yaml
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..db import ListingRow, RunRow, SessionFactory
from ..models import LeadStatus

_TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TIERS = ["HOT", "WARM", "WATCH"]
# Pages anyone may open, even when DASHBOARD_PASSWORD is set: the public buyer forms.
PUBLIC_PATHS = {
    "/healthz", "/buy", "/sell", "/thanks", "/privacy", "/deals", "/sitemap.xml", "/robots.txt",
    "/search",
}  # fmt: skip
SECRET_FIELDS = (
    "smtp_password",
    "dashboard_password",
    "resend_api_key",
    "sendgrid_api_key",
    "database_url",
)


def price_chart_svg(points: list[tuple[str, int]], width: int = 560, height: int = 180) -> str:
    """A small inline SVG line chart of price over time. No JavaScript needed."""
    if not points:
        return ""
    pad = 36
    prices = [p for _, p in points]
    lo, hi = min(prices), max(prices)
    span = max(hi - lo, 1)
    n = len(points)

    def xy(i: int, price: int) -> tuple[float, float]:
        x = pad + (width - 2 * pad) * (i / (n - 1) if n > 1 else 0.5)
        y = height - pad - (height - 2 * pad) * ((price - lo) / span if hi != lo else 0.5)
        return round(x, 1), round(y, 1)

    coords = [xy(i, p) for i, (_, p) in enumerate(points)]
    path = " ".join(f"{x},{y}" for x, y in coords)
    dots = "".join(
        f'<circle cx="{x}" cy="{y}" r="3.5"><title>{d}: ${p:,}</title></circle>'
        for (x, y), (d, p) in zip(coords, points, strict=True)
    )
    return (
        f'<svg viewBox="0 0 {width} {height}" class="chart" role="img" '
        f'aria-label="Price history from ${points[0][1]:,} to ${points[-1][1]:,}">'
        f'<text x="4" y="{pad - 8}" class="axis">${hi:,}</text>'
        f'<text x="4" y="{height - pad + 18}" class="axis">${lo:,}</text>'
        f'<polyline points="{path}" fill="none" stroke-width="2.5"/>{dots}</svg>'
    )


def csv_response(filename: str, header: list[str], rows: list[list[Any]]) -> Response:
    """A CSV download. Cells that look like formulas are quoted so spreadsheets show text."""
    import csv
    import io

    def safe(value: Any) -> Any:
        text = str(value)
        return "'" + text if text[:1] in ("=", "+", "-", "@") and not text[1:2].isdigit() else value

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows([[safe(cell) for cell in row] for row in rows])
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def get_session(request: Request) -> Iterator[Session]:
    factory: SessionFactory = request.app.state.session_factory
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]


def _password_ok(request: Request, password: str) -> bool:
    header = request.headers.get("authorization", "")
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic" or not encoded:
        return False
    try:
        _user, _, given = base64.b64decode(encoded).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return secrets.compare_digest(given.encode(), password.encode())


def create_app(cfg: AppConfig, factory: SessionFactory) -> FastAPI:
    app = FastAPI(title="oc-car-leads", docs_url=None, redoc_url=None)
    app.state.session_factory = factory
    password = cfg.settings.dashboard_password

    if password:

        @app.middleware("http")
        async def require_password(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            path = request.url.path
            if (
                path in PUBLIC_PATHS
                or path.startswith("/deals/")
                or _password_ok(request, password)
            ):
                return await call_next(request)
            return Response(
                "Password required",
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="oc-car-leads"'},
            )

    def page(request: Request, name: str, **context: Any) -> HTMLResponse:
        return _TEMPLATES.TemplateResponse(
            request, name, {"region": cfg.region.name, "tiers": TIERS, **context}
        )

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    from .buyer_routes import register_buyer_routes

    register_buyer_routes(app, cfg, page)
    from .intent_routes import register_intent_routes

    register_intent_routes(app, cfg, page)
    from .intent_routes import register_find_routes

    register_find_routes(app, cfg, page)
    from .intent_routes import register_scripts_route

    register_scripts_route(app, cfg, page)

    @app.get("/", response_class=HTMLResponse)
    def leads(
        request: Request,
        session: SessionDep,
        tier: str = "",
        model: str = "",
        source: str = "",
        zip: str = "",
        status: str = "",
        price_min: str = "",
        price_max: str = "",
        show_all: str = "",
    ) -> HTMLResponse:
        query = select(ListingRow).where(
            ListingRow.status == "active", ListingRow.duplicate_of_id.is_(None)
        )
        if tier:
            query = query.where(ListingRow.lead_tier == tier)
        elif not show_all:
            query = query.where(ListingRow.lead_tier.is_not(None))
        if model:
            query = query.where(ListingRow.model == model)
        if source:
            query = query.where(ListingRow.source == source)
        if zip:
            query = query.where((ListingRow.zip == zip) | (ListingRow.search_zip == zip))
        if status:
            query = query.where(ListingRow.lead_status == status)
        if price_min.isdigit():
            query = query.where(ListingRow.price >= int(price_min))
        if price_max.isdigit():
            query = query.where(ListingRow.price <= int(price_max))
        rows = session.scalars(
            query.order_by(ListingRow.lead_score.desc(), ListingRow.first_seen.desc()).limit(500)
        ).all()
        models = session.scalars(
            select(ListingRow.model)
            .where(ListingRow.model.is_not(None))
            .distinct()
            .order_by(ListingRow.model)
        ).all()
        sources = session.scalars(
            select(ListingRow.source).distinct().order_by(ListingRow.source)
        ).all()
        counts = dict(
            session.execute(
                select(ListingRow.lead_tier, func.count())
                .where(ListingRow.status == "active", ListingRow.duplicate_of_id.is_(None))
                .group_by(ListingRow.lead_tier)
            ).all()
        )
        filters = {
            "tier": tier, "model": model, "source": source, "zip": zip, "status": status,
            "price_min": price_min, "price_max": price_max, "show_all": show_all,
        }  # fmt: skip
        context = {
            "rows": rows, "models": models, "sources": sources, "filters": filters,
            "counts": counts, "statuses": [s.value for s in LeadStatus],
        }  # fmt: skip
        if request.headers.get("HX-Request") and request.headers.get("HX-Target") == "leads-table":
            return page(request, "_leads_table.html", **context)
        return page(request, "leads.html", **context)

    @app.get("/leads/{listing_id}", response_class=HTMLResponse)
    def lead_detail(request: Request, listing_id: int, session: SessionDep) -> HTMLResponse:
        row = session.get(ListingRow, listing_id)
        if row is None:
            raise HTTPException(status_code=404, detail="No such listing")
        points = [(p.seen_at.strftime("%b %d %H:%M"), p.price) for p in row.prices]
        duplicates = session.scalars(
            select(ListingRow).where(ListingRow.duplicate_of_id == row.id)
        ).all()
        return page(
            request,
            "lead.html",
            row=row,
            chart=price_chart_svg(points),
            points=points,
            duplicates=duplicates,
            statuses=[s.value for s in LeadStatus],
        )

    @app.post("/leads/{listing_id}/status", response_model=None)
    def update_status(
        request: Request,
        listing_id: int,
        session: SessionDep,
        lead_status: Annotated[str, Form()],
        notes: Annotated[str, Form()] = "",
    ) -> Response:
        row = session.get(ListingRow, listing_id)
        if row is None:
            raise HTTPException(status_code=404, detail="No such listing")
        if lead_status not in {s.value for s in LeadStatus}:
            raise HTTPException(status_code=400, detail="Unknown status")
        row.lead_status = lead_status
        row.notes = notes.strip()
        if request.headers.get("HX-Request"):
            return page(request, "_status_saved.html", row=row)
        return RedirectResponse(f"/leads/{listing_id}", status_code=303)

    @app.get("/runs", response_class=HTMLResponse)
    def runs(request: Request, session: SessionDep) -> HTMLResponse:
        rows = session.scalars(select(RunRow).order_by(RunRow.id.desc()).limit(100)).all()
        return page(request, "runs.html", runs=rows)

    @app.get("/config", response_class=HTMLResponse)
    def config_view(request: Request) -> HTMLResponse:
        settings = cfg.settings.model_dump()
        env_view = {
            key: ("set" if value else "not set") if key in SECRET_FIELDS else value
            for key, value in settings.items()
        }
        file_yaml = yaml.safe_dump(cfg.file.model_dump(mode="json"), sort_keys=False)
        return page(request, "config.html", file_yaml=file_yaml, env=env_view)

    return app
