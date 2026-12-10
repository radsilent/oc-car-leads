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
