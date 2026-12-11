# Changelog

## Unreleased

- Scope: the project is now buyer lead generation for an independent car-shopping helper; the
  README opens with what each page does and how buyers arrive.
- Public Orange County car search (`/search`) with alert signup, and a Searches page.
- Broker mode, a Scripts page, a Find buyers page, and readiness scores for buyers.
- `scripts/make-reel.sh`: free 15 second vertical reel for social posts.
- People looking: free search for public posts from people who want to buy a car, scored for
  intent, model, budget, place and recency (Tavily or Exa free plans).
- Buyer leads: public deal pages, buy and trade-in forms with recorded consent, manual entry,
  vendor CSV import, channel tracking, and CSV export.
- Email when a new car fits a buyer who already asked.
- Drivetrain, fuel and engine from the NHTSA VIN decoder.
- The app scrapes on start, restarts itself if it stops, and the public URL falls back to
  localhost.run when Cloudflare rate-limits quick tunnels.

## 0.1.0 (2026-12-10)

First release.

- CarGurus adapter reading embedded app state (with deal rating and market estimate) and a
  JSON-LD fallback; first result page only, as its robots.txt requires.
- Cars.com adapter reading schema.org JSON-LD. Cars.com currently blocks automated access, so runs
  record it as a clean skip.
- Polite fetcher: RFC 9309 robots.txt with wildcards, 3 to 6 second per-site delay with jitter,
  exponential backoff on 429 and 5xx, stop a source after repeated blocks, honest User-Agent,
  optional Playwright rendering.
- Storage with SQLAlchemy 2.0 and Alembic: listings, price history, runs, notifications. SQLite by
  default, Postgres through DATABASE_URL.
- Dedupe across overlapping ZIP searches and cross-site VIN matching.
- Scoring engine with configurable weights and HOT, WARM, WATCH tiers.
- Email: one batched instant alert per run for HOT leads, daily digest at 8:00 AM Pacific, test
  email; SMTP (iCloud), Resend or SendGrid.
- Dashboard (FastAPI, Jinja2, HTMX): filters, lead detail with price history chart, lead status
  and notes, run history, config view.
- CLI: scrape, score, notify, run, serve, export, sources, db upgrade.
- Docker and docker compose, GitHub Actions CI and scheduled scrape workflow.
