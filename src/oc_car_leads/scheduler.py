"""In-app scheduling with APScheduler.

Scrape, score and alert every N hours; send the digest every morning.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .buyers import notify_new_matches
from .config import AppConfig
from .db import RunRow, SessionFactory, session_scope
from .log import get_logger
from .notify import NotConfigured, notify_digest, notify_instant
from .pipeline import run_scrape

log = get_logger(__name__)


def scrape_and_alert(cfg: AppConfig, factory: SessionFactory) -> None:
    run_id = run_scrape(cfg, factory)
    try:
        from .vin import enrich_vins

        with session_scope(factory) as session:
            enrich_vins(session, cfg)
    except Exception as exc:  # details are a bonus; never block alerts on them
        log.warning("vin.skipped", error=str(exc))
    try:
        with session_scope(factory) as session:
            sent = notify_instant(session, cfg)
            sent += notify_new_matches(session, cfg)
            run = session.get(RunRow, run_id)
            if run is not None:
                run.emails_sent = sent
    except NotConfigured as exc:
        log.warning("notify.skipped", reason=str(exc))


def send_digest(cfg: AppConfig, factory: SessionFactory) -> None:
    try:
        with session_scope(factory) as session:
            notify_digest(session, cfg)
    except NotConfigured as exc:
        log.warning("digest.skipped", reason=str(exc))


def search_intent(cfg: AppConfig, factory: SessionFactory) -> None:
    from .intent import NotConfigured as SearchNotConfigured
    from .intent import notify_intent, run_intent

    try:
        with session_scope(factory) as session:
            run_intent(session, cfg)
            notify_intent(session, cfg)
    except SearchNotConfigured as exc:
        log.info("intent.skipped", reason=str(exc))
    except Exception as exc:  # keep the scheduler alive whatever one run does
        log.error("intent.failed", error=str(exc))


def build_scheduler(cfg: AppConfig, factory: SessionFactory) -> Any:
    sched = cfg.file.schedule
    hour, minute = (int(part) for part in sched.digest_time.split(":", 1))
    scheduler = BackgroundScheduler(timezone=sched.timezone)
    scheduler.add_job(
        scrape_and_alert,
        IntervalTrigger(hours=sched.scrape_every_hours),
        args=[cfg, factory],
        id="scrape",
        max_instances=1,
        coalesce=True,
        # Scrape a minute after start too, so a restart never leaves a long gap.
        next_run_time=datetime.now(UTC) + timedelta(minutes=1),
    )
    scheduler.add_job(
        send_digest,
        CronTrigger(hour=hour, minute=minute, timezone=sched.timezone),
        args=[cfg, factory],
        id="digest",
        max_instances=1,
        coalesce=True,
    )
    intent = cfg.file.intent
    if intent.enabled and intent.runs_per_day > 0:
        scheduler.add_job(
            search_intent,
            IntervalTrigger(hours=24 / intent.runs_per_day),
            args=[cfg, factory],
            id="intent",
            max_instances=1,
            coalesce=True,
            next_run_time=datetime.now(UTC) + timedelta(minutes=2),
        )
    return scheduler
