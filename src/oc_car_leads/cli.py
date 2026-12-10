"""The `leads` command."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from .config import AppConfig, load_config
from .db import ListingRow, RunRow, SessionFactory, make_engine, make_session_factory, session_scope
from .db import upgrade_db as _upgrade_db
from .log import configure_logging, get_logger

app = typer.Typer(help="Find, score and alert on car listing leads.", no_args_is_help=True)
db_app = typer.Typer(help="Database maintenance.")
app.add_typer(db_app, name="db")
buyers_app = typer.Typer(help="Buyer leads: people who asked for help buying or selling.")
app.add_typer(buyers_app, name="buyers")
log = get_logger(__name__)

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to config.yaml")]


def _setup(config: Path | None) -> tuple[AppConfig, SessionFactory]:
    cfg = load_config(config)
    configure_logging(cfg.settings.log_level, cfg.settings.log_json)
    _upgrade_db(cfg.settings.database_url)
    return cfg, make_session_factory(make_engine(cfg.settings.database_url))


@app.command()
def scrape(
    config: ConfigOpt = None,
    source: Annotated[
        list[str] | None, typer.Option("--source", "-s", help="Only this source (repeatable)")
    ] = None,
) -> None:
    """Fetch listings from every enabled source, store them and score them."""
    from .pipeline import run_scrape

    cfg, factory = _setup(config)
    run_id = run_scrape(cfg, factory, only=source or None)
    with session_scope(factory) as session:
        run = session.get(RunRow, run_id)
        assert run is not None
        typer.echo(
            f"Run #{run.id} {run.status}: {run.listings_seen} listings seen, "
            f"{run.new_listings} new, {run.price_drops} price drops, {run.removed} removed."
        )
        for name, stat in run.source_stats.items():
            if name == "leads":
                typer.echo(f"  leads: {stat}")
            else:
                detail = f" ({stat['detail']})" if stat.get("detail") else ""
                typer.echo(f"  {name}: {stat['status']}, {stat['listings']} listings{detail}")


@app.command()
def score(config: ConfigOpt = None) -> None:
    """Re-score every active listing (after changing weights in config.yaml)."""
    from .pipeline import run_score

    cfg, factory = _setup(config)
    counts = run_score(cfg, factory)
    typer.echo(
        f"Scored {counts['scored']}: {counts['HOT']} HOT, "
        f"{counts['WARM']} WARM, {counts['WATCH']} WATCH"
    )


@app.command()
def notify(
    config: ConfigOpt = None,
    digest: Annotated[bool, typer.Option("--digest", help="Send the daily digest")] = False,
    test: Annotated[
        bool, typer.Option("--test", help="Send a sample email to check setup")
    ] = False,
) -> None:
    """Email HOT leads not alerted yet (batched), the daily digest, or a test email."""
    from .notify import NotConfigured, notify_digest, notify_instant, send_test

    cfg, factory = _setup(config)
    try:
        if test:
            send_test(cfg)
            typer.echo(f"Test email sent to {', '.join(cfg.settings.recipients)}")
            return
        with session_scope(factory) as session:
            sent = notify_digest(session, cfg) if digest else notify_instant(session, cfg)
        typer.echo("Email sent." if sent else "Nothing new to alert.")
    except NotConfigured as exc:
        typer.echo(f"Email is not set up: {exc}. See README, section Email setup.", err=True)
        raise typer.Exit(code=2) from exc


@app.command()
def run(config: ConfigOpt = None) -> None:
    """Scrape, score and send instant alerts once (for cron and GitHub Actions)."""
    from .scheduler import scrape_and_alert

    cfg, factory = _setup(config)
    scrape_and_alert(cfg, factory)
    typer.echo("Done.")


@app.command()
def intent(config: ConfigOpt = None) -> None:
    """Search public posts for people looking to buy a car, score them, email the best."""
    from .intent import NotConfigured as SearchNotConfigured
    from .intent import notify_intent, run_intent

    cfg, factory = _setup(config)
    try:
        with session_scope(factory) as session:
            stats = run_intent(session, cfg)
            sent = notify_intent(session, cfg)
    except SearchNotConfigured as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"{stats.queries} searches, {stats.hits} results, {stats.new} new posts, "
        f"{sent} emailed, {len(stats.errors)} errors."
    )
    for error in stats.errors:
        typer.echo(f"  {error}")


@app.command()
def serve(
    config: ConfigOpt = None,
    host: Annotated[str, typer.Option(help="Interface to listen on")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port")] = 8000,
    scheduler: Annotated[
        bool, typer.Option("--scheduler/--no-scheduler", help="Run scheduled scrapes and digests")
    ] = True,
) -> None:
    """Start the dashboard (and, by default, the scheduler)."""
    import uvicorn

    from .scheduler import build_scheduler
    from .web import create_app

    cfg, factory = _setup(config)
    sched = None
    if scheduler:
        sched = build_scheduler(cfg, factory)
        sched.start()
        typer.echo(
            f"Scheduler on: scrape every {cfg.file.schedule.scrape_every_hours}h, "
            f"digest at {cfg.file.schedule.digest_time} {cfg.file.schedule.timezone}"
        )
    try:
        uvicorn.run(create_app(cfg, factory), host=host, port=port, log_level="info")
    finally:
        if sched is not None:
            sched.shutdown(wait=False)


@app.command()
def export(
    config: ConfigOpt = None,
    csv_path: Annotated[Path, typer.Option("--csv", help="Where to write the CSV")] = Path(
        "leads.csv"
    ),
    all_listings: Annotated[bool, typer.Option("--all", help="Include non-leads")] = False,
) -> None:
    """Export leads to CSV."""
    _cfg, factory = _setup(config)
    columns = [
        "id", "lead_tier", "lead_score", "year", "make", "model", "trim", "price", "mileage",
        "seller_type", "seller_name", "city", "zip", "distance_miles", "source", "url", "vin",
        "deal_badge", "first_seen", "last_seen", "lead_status", "notes",
    ]  # fmt: skip
    with session_scope(factory) as session:
        query = select(ListingRow).where(
            ListingRow.status == "active", ListingRow.duplicate_of_id.is_(None)
        )
        if not all_listings:
            query = query.where(ListingRow.lead_tier.is_not(None))
        rows = session.scalars(query.order_by(ListingRow.lead_score.desc())).all()
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        with csv_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([*columns, "reasons"])
            for row in rows:
                writer.writerow([getattr(row, c) for c in columns] + ["; ".join(row.deal_reasons)])
    typer.echo(f"Wrote {len(rows)} rows to {csv_path}")


@app.command("sources")
def list_sources() -> None:
    """List the registered source adapters."""
    from .sources import available_sources

    for name, cls in sorted(available_sources().items()):
        typer.echo(f"{name}: {cls.__module__}")


@buyers_app.command("import")
def buyers_import(
    path: Annotated[Path, typer.Argument(help="CSV file from a lead vendor")],
    consent_confirmed: Annotated[
        bool,
        typer.Option(
            "--consent-confirmed",
            help="The vendor guarantees every row agreed to be contacted (TCPA). Without this, "
            "only rows with a yes in a consent/opt_in column may be called or texted.",
        ),
    ] = False,
    config: ConfigOpt = None,
) -> None:
    """Import purchased buyer leads from a CSV file."""
    from .buyers import import_vendor_file

    cfg, factory = _setup(config)
    with session_scope(factory) as session:
        imported, skipped, messages = import_vendor_file(
            session, path, cfg.settings, consent_confirmed=consent_confirmed
        )
    for message in messages[:20]:
        typer.echo(f"  {message}")
    typer.echo(f"Imported {imported} leads, skipped {skipped}.")


@buyers_app.command("list")
def buyers_list(
    status: Annotated[str, typer.Option(help="Only this status, e.g. New")] = "",
    config: ConfigOpt = None,
) -> None:
    """List buyer leads with how many current listings match each one."""
    from .buyers import lead_summary, matching_listings
    from .db import BuyerLeadRow

    _cfg, factory = _setup(config)
    with session_scope(factory) as session:
        query = select(BuyerLeadRow).order_by(BuyerLeadRow.created_at.desc())
        if status:
            query = query.where(BuyerLeadRow.status == status)
        rows = session.scalars(query).all()
        for row in rows:
            matches = len(matching_listings(session, row, limit=50))
            typer.echo(f"#{row.id} [{row.status}] {lead_summary(row)} ({matches} matches)")
        if not rows:
            typer.echo("No buyer leads yet.")


@db_app.command("upgrade")
def db_upgrade(config: ConfigOpt = None) -> None:
    """Apply database migrations."""
    cfg = load_config(config)
    _upgrade_db(cfg.settings.database_url)
    typer.echo("Database is up to date.")


if __name__ == "__main__":  # pragma: no cover
    app()
