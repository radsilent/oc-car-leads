"""In-app scheduling with APScheduler.

Scrape, score and alert every N hours; send the digest every morning.
"""

from __future__ import annotations

from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import AppConfig
from .db import RunRow, SessionFactory, session_scope
from .log import get_logger
from .notify import NotConfigured, notify_digest, notify_instant
from .pipeline import run_scrape

log = get_logger(__name__)


def scrape_and_alert(cfg: AppConfig, factory: SessionFactory) -> None:
    run_id = run_scrape(cfg, factory)
    try:
        with session_scope(factory) as session:
            sent = notify_instant(session, cfg)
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
    )
    scheduler.add_job(
        send_digest,
        CronTrigger(hour=hour, minute=minute, timezone=sched.timezone),
        args=[cfg, factory],
        id="digest",
        max_instances=1,
        coalesce=True,
    )
    return scheduler
