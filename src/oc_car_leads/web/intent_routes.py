"""People looking for a car: public posts found by search, scored for buying intent."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..db import IntentPostRow, get_meta
from ..intent import INTENT_STATUSES, all_queries
from . import csv_response, get_session

PageFn = Callable[..., HTMLResponse]
SessionDep = Annotated[Session, Depends(get_session)]


def register_intent_routes(app: FastAPI, cfg: AppConfig, page: PageFn) -> None:
    @app.get("/intent", response_class=HTMLResponse)
    def intent(
        request: Request,
        session: SessionDep,
        status: str = "New",
        min_score: int = 30,
        model: str = "",
    ) -> HTMLResponse:
        query = select(IntentPostRow).where(IntentPostRow.score >= min_score)
        if status:
            query = query.where(IntentPostRow.status == status)
        if model:
            query = query.where(IntentPostRow.model == model)
        rows = session.scalars(
            query.order_by(IntentPostRow.score.desc(), IntentPostRow.found_at.desc()).limit(300)
        ).all()
        counts = dict(
            session.execute(
                select(IntentPostRow.status, func.count()).group_by(IntentPostRow.status)
            ).all()
        )
        intent_cfg = cfg.file.intent
        info: dict[str, Any] = {
            "has_key": bool(cfg.settings.tavily_api_key or cfg.settings.exa_api_key),
            "total_queries": len(all_queries(intent_cfg)),
            "per_run": intent_cfg.max_queries_per_run,
            "runs_per_day": intent_cfg.runs_per_day,
            "last_run": get_meta(session, "intent_last_run") or "never",
            "domains": intent_cfg.domains,
        }
        return page(
            request,
            "intent.html",
            rows=rows,
            counts=counts,
            statuses=INTENT_STATUSES,
            models=intent_cfg.models,
            filters={"status": status, "min_score": min_score, "model": model},
            info=info,
        )

    @app.get("/intent.csv")
    def intent_csv(session: SessionDep) -> Response:
        rows = session.scalars(select(IntentPostRow).order_by(IntentPostRow.score.desc())).all()
        header = [
            "score",
            "kind",
            "model",
            "budget",
            "place",
            "url",
            "title",
            "posted",
            "found",
            "status",
            "notes",
        ]
        body = [
            [
                r.score,
                r.kind,
                r.model or "",
                r.budget or "",
                r.place or "",
                r.url,
                r.title,
                r.published_at.date().isoformat() if r.published_at else "",
                r.found_at.date().isoformat(),
                r.status,
                r.notes,
            ]
            for r in rows
        ]
        return csv_response("people-looking.csv", header, body)

    @app.post("/intent/{post_id}/status", response_class=HTMLResponse)
    def intent_status(
        request: Request,
        post_id: int,
        session: SessionDep,
        status: Annotated[str, Form()],
        notes: Annotated[str, Form()] = "",
    ) -> Response:
        if status not in INTENT_STATUSES:
            raise HTTPException(400, "Unknown status")
        row = session.get(IntentPostRow, post_id)
        if row is None:
            raise HTTPException(404, "Post not found")
        row.status = status
        row.notes = notes
        if request.headers.get("HX-Request"):
            return page(request, "_buyer_status_saved.html", status=status)
        return RedirectResponse("/intent", status_code=303)


def search_links(cfg: AppConfig) -> list[dict[str, Any]]:
    """Ready-made searches for people asking to buy, for a person to open and read."""
    from urllib.parse import quote_plus

    intent = cfg.file.intent
    region = "Orange County"
    sites = "site:reddit.com OR site:nextdoor.com OR site:facebook.com OR site:quora.com"
    groups: list[dict[str, Any]] = []
    for model in intent.models:
        phrase = f'"{model}" ("looking for" OR "looking to buy" OR "want to buy" OR ISO OR WTB)'
        q = f'{phrase} ({region} OR Irvine OR Anaheim OR "Santa Ana" OR "Huntington Beach")'
        groups.append(
            {
                "model": model,
                "links": [
                    ("Google, past week", "https://www.google.com/search?tbs=qdr:w&q="
                     + quote_plus(f"{q} {sites}")),
                    ("Google, past month", "https://www.google.com/search?tbs=qdr:m&q="
                     + quote_plus(f"{q} {sites}")),
                    ("Craigslist Wanted", "https://orangecounty.craigslist.org/search/waa?query="
                     + quote_plus(f"{model}")),
                    ("Facebook posts", "https://www.facebook.com/search/posts?q="
                     + quote_plus(f"looking for {model} {region}")),
                ],
            }
        )  # fmt: skip
    groups.append(
        {
            "model": "Any car",
            "links": [
                ("Google: OC dealer advice, past week", "https://www.google.com/search?tbs=qdr:w&q="
                 + quote_plus(f'("which dealer" OR "dealer recommendation" OR "buying a car") '
                              f'("{region}" OR Irvine OR Anaheim) {sites}')),
                ("Craigslist Wanted: car", "https://orangecounty.craigslist.org/search/waa?query="
                 + quote_plus("car OR truck OR suv")),
                ("Facebook posts: ISO car OC", "https://www.facebook.com/search/posts?q="
                 + quote_plus(f"ISO car {region}")),
                ("Nextdoor: car dealer recommendations", "https://nextdoor.com/search/posts/?query="
                 + quote_plus("car dealer recommendation")),
            ],
        }
    )  # fmt: skip
    return groups


def register_find_routes(app: FastAPI, cfg: AppConfig, page: PageFn) -> None:
    from datetime import datetime as _dt

    from ..db import utcnow
    from ..intent import SearchHit, canonical_url, score_hit

    @app.get("/find", response_class=HTMLResponse)
    def find(request: Request, added: str = "", error: str = "") -> HTMLResponse:
        return page(request, "find.html", groups=search_links(cfg), added=added, error=error)

    @app.post("/find")
    def find_add(
        session: SessionDep,
        url: Annotated[str, Form()],
        title: Annotated[str, Form()] = "",
        text: Annotated[str, Form()] = "",
        posted: Annotated[str, Form()] = "",
    ) -> Response:
        from urllib.parse import quote_plus, urlsplit

        url = url.strip()
        if not url.startswith(("http://", "https://")) or not urlsplit(url).netloc:
            return RedirectResponse(
                "/find?error=" + quote_plus("Paste the full link to the post"), 303
            )
        clean = canonical_url(url)
        if session.scalars(select(IntentPostRow).where(IntentPostRow.url == clean)).first():
            return RedirectResponse("/find?error=" + quote_plus("That post is already saved"), 303)
        published = None
        if posted:
            try:
                published = _dt.fromisoformat(posted).replace(tzinfo=utcnow().tzinfo)
            except ValueError:
                published = None
        now = utcnow()
        hit = SearchHit(url=url, title=title.strip()[:500], snippet=text.strip()[:1500],
                        published_at=published)  # fmt: skip
        result = score_hit(hit, cfg.file.intent, now)
        session.add(
            IntentPostRow(
                url=clean, domain=urlsplit(clean).netloc, title=hit.title or clean,
                snippet=hit.snippet, published_at=published, found_at=now, query="added by hand",
                kind=result.kind, model=result.model, budget=result.budget, place=result.place,
                score=max(result.score, 1), reasons=[*result.reasons, "Added by hand"],
                status="New", notes="", alerted=True,
            )
        )  # fmt: skip
        return RedirectResponse(f"/find?added={result.score}", 303)
