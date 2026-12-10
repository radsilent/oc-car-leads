"""People looking for a car: public posts found by search, scored for buying intent."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import AppConfig
from ..db import BuyerLeadRow, IntentPostRow, get_meta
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
        name: Annotated[str, Form()] = "",
        phone: Annotated[str, Form()] = "",
        email: Annotated[str, Form()] = "",
        self_posted: Annotated[str, Form()] = "",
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
        has_contact = bool(phone.strip() or email.strip())
        if has_contact and not self_posted:
            return RedirectResponse(
                "/find?error="
                + quote_plus(
                    "Only save a phone or email the person posted themselves in that post; "
                    "tick the box to confirm"
                ),
                303,
            )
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
        if has_contact:
            from ..buyers import POSTED_CONTACT_NOTE, clean_phone

            post = session.scalars(select(IntentPostRow).where(IntentPostRow.url == clean)).one()
            lead = BuyerLeadRow(
                created_at=now, kind=result.kind, source="public post", source_url=clean,
                channel=urlsplit(clean).netloc[:60], name=(name.strip() or "Unknown")[:120],
                email=email.strip()[:200] or None, phone=clean_phone(phone) or None,
                wanted_make="Toyota" if result.model else None, wanted_model=result.model,
                budget_max=result.budget, message=(hit.title + "\n" + hit.snippet).strip()[:2000],
                consent_contact=False, consent_text="", status="New",
                notes=POSTED_CONTACT_NOTE, alerted=True,
            )  # fmt: skip
            session.add(lead)
            session.flush()
            post.lead_id = lead.id
            post.status = "Became a lead"
            return RedirectResponse(f"/buyers/{lead.id}", 303)
        return RedirectResponse(f"/find?added={result.score}", 303)


def scripts(cfg: AppConfig, base: str) -> list[dict[str, str]]:
    """Messages Aden can copy: replies to want-to-buy posts, follow-ups and referral asks."""
    st = cfg.settings
    intro = f"I'm {st.broker_name}, an" if st.broker_name else "I'm an"
    biz = st.business_name
    phone = f" or call me at {st.broker_phone}" if st.broker_phone else ""
    region = cfg.file.region.name.split(",")[0]
    buy = f"{base}/buy"
    deals = f"{base}/deals"
    return [
        {
            "title": "Reply to someone looking for a car",
            "when": "Under a public post where someone asks for help buying.",
            "text": (
                f"Hi! {intro} independent car broker in {region} ({biz}). I search every "
                f"dealer and private listing around here for the exact car and budget you "
                f"want, and I can do the negotiating. If you want, tell me the model, budget and "
                f"timing here: {buy}?ref=reply{phone}. No cost to ask and no obligation."
            ),
        },
        {
            "title": "Reply when you already see a match",
            "when": "When the Cars for sale page has a good one for what they asked.",
            "text": (
                "Hi! I saw you're looking for a [MODEL] around [BUDGET]. There's a [YEAR MODEL "
                "TRIM] with [MILES] miles listed at [PRICE] near [CITY], priced below similar "
                f"cars nearby. I'm an independent broker ({biz}) and can check it out and "
                f"negotiate for you. Details and more like it: {deals}?ref=reply{phone}."
            ),
        },
        {
            "title": "Follow up after 3 days",
            "when": "If they replied once and went quiet.",
            "text": (
                "Hi [NAME], checking in on your [MODEL] search. Two new ones came up this week "
                "in your range. Want me to send them over? If you've already found one, "
                "congratulations, and just let me know so I stop looking."
            ),
        },
        {
            "title": "Ask friends and family",
            "when": "Text or post to people who know you.",
            "text": (
                f"Quick favor: I've started helping people in {region} find and negotiate cars as "
                "an independent broker. If you know anyone shopping for a car or thinking of "
                f"trading theirs in, could you send them this link? {buy}?ref=referral "
                "Thank you, it means a lot."
            ),
        },
        {
            "title": "Ask a past customer for a referral",
            "when": "People you helped before.",
            "text": (
                "Hi [NAME], hope the car is treating you well! I now work as an independent "
                f"broker, so I can find any make from any dealer. If a friend or family member "
                f"is shopping, I'd be grateful for an introduction: {buy}?ref=referral{phone}."
            ),
        },
        {
            "title": "Post in a local group (Facebook, Nextdoor)",
            "when": "Only in groups whose rules allow service posts.",
            "text": (
                f"Shopping for a car in {region}? {intro} independent car broker: tell me the "
                "car and budget, and I'll search every dealer and private listing, flag the "
                f"good deals and handle the negotiating. Today's best priced cars: "
                f"{deals}?ref=facebook . Tell me what you want: {buy}?ref=facebook"
            ),
        },
    ]


def register_scripts_route(app: FastAPI, cfg: AppConfig, page: PageFn) -> None:
    @app.get("/scripts", response_class=HTMLResponse)
    def scripts_page(request: Request) -> HTMLResponse:
        base = str(request.base_url).rstrip("/")
        missing = [label for label, value in (
            ("BROKER_NAME", cfg.settings.broker_name),
            ("BROKER_PHONE", cfg.settings.broker_phone),
            ("BROKER_LICENSE", cfg.settings.broker_license),
        ) if not value]  # fmt: skip
        return page(request, "scripts.html", items=scripts(cfg, base), missing=missing)
