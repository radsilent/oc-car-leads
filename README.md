# oc-car-leads

Finds public car listings, scores them as leads, shows them on a dashboard, and emails alerts.
It starts with Toyota vehicles around Orange County, California. Regions, makes, scoring and
sources are all configuration.

- **Sources:** CarGurus (working), Cars.com (adapter included; Cars.com currently blocks automated
  access, so it is logged as a clean skip). New sources are one adapter file.
- **Leads:** new listings, price drops, prices below the median of comparable cars, the source's
  own deal badge, and a boost for private sellers. Each lead gets a score from 0 to 100 and a tier:
  HOT, WARM or WATCH.
- **Dashboard:** filter leads, see price history, track status (New, Contacted, Not Interested,
  Sold/Gone) and notes, review every run and its errors.
- **Email:** one batched email per run for new HOT leads, plus a daily digest at 8:00 AM Pacific.

## Contents

- [How it works](#how-it-works)
- [Quick start (local)](#quick-start-local)
- [Quick start (Docker)](#quick-start-docker)
- [Commands](#commands)
- [Configuration](#configuration)
- [Email setup](#email-setup)
- [Adding a source](#adding-a-source)
- [Running on GitHub Actions](#running-on-github-actions)
- [Troubleshooting](#troubleshooting)
- [Responsible use and terms of service](#responsible-use-and-terms-of-service)

## People looking for a car (free)

The **People looking** page finds public posts where someone says they want a car near you: "looking
to buy a used RAV4 in Irvine", "first car, budget $20k, which OC dealer?". It runs search phrases
(model by place, set under `intent:` in `config.yaml`) through the Tavily search API, limited to
forums and community sites, and scores each result for buying language, the model, a budget, a
local place and how recent it is. The best ones are emailed. Aden opens the post and replies there.

- **Free:** Tavily's free plan is 1,000 searches a month with no card (sign up at app.tavily.com,
  put the key in `.env` as `TAVILY_API_KEY`). The default of 10 searches twice a day uses about 600.
- **Only search results are read** (title, link, snippet, date). The sites' own pages are not
  fetched, and nobody's phone number or email is collected. Reply on each site under its rules.
- Run it now with `uv run leads intent`; the dashboard also runs it on its own schedule.
- No Tavily key? Exa works too: put a free key from exa.ai in `.env` as `EXA_API_KEY`.

**New cars for open buyers:** after every scrape, cars that fit a buyer who is still New,
Contacted or Working, and that appeared after they asked, are emailed in one message, each car
once. **VIN details:** drivetrain, fuel and engine come from the free NHTSA VIN decoder (no key),
so "AWD" and "Hybrid" show on every car with a VIN. **CSV:** the Buyers and People looking pages
each have a Download CSV link.

## Buyer leads

The app also collects **buyer leads**: people who ask for help buying, selling or trading in a
car. Every lead comes from the person themselves, with their consent recorded.

- **Public pages** (no password, even when `DASHBOARD_PASSWORD` is set):
  - `/deals` and `/deals/<make>-<model>`: local deal pages built from the live listings (facts
    only, no photos or seller names). Search engines can index them (`/sitemap.xml`,
    `/robots.txt`). Every car has an "I want this one" button.
  - `/buy`: "Tell us the car you want" form. `/sell`: sell or trade-in form.
  - `/privacy`: the privacy notice. Calls and texts need the consent box (TCPA); the exact
    wording and time are stored with the lead.
- **Channels:** add `?ref=craigslist` (or `utm_source=`) to any public link and leads from it
  are tagged, so you can see which posts and groups work. The Buyers page lists ready links.
- **Dashboard → Buyers:** every lead with the cars that fit their model, budget, year and miles
  right now, a status (New, Contacted, Working, Won, Lost, Do not contact) and notes. Add people
  who reached out elsewhere with "Add a lead by hand".
- **Email alert** for every new lead, with the best matching cars.
- **Vendor leads:** `uv run leads buyers import leads.csv`. Rows without a yes in a
  consent/opt_in column are marked "Do not contact" unless you pass `--consent-confirmed`.

Set `BUSINESS_NAME` and `BUSINESS_CONTACT` in `.env`; they appear on the public pages and in the
consent wording. In California, charging buyers a fee to find a car needs a dealer license with
the auto broker endorsement.

## How it works

```mermaid
flowchart LR
    CFG[config.yaml + .env] --> Q[Search queries<br/>one per make and ZIP]
    Q --> A1[CarGurus adapter]
    Q --> A2[Cars.com adapter]
    Q --> A3[Your adapter]
    A1 & A2 & A3 --> F[Polite fetcher<br/>robots.txt, rate limit, backoff]
    F --> N[Normalize and dedupe<br/>by source id, then VIN]
    N --> DB[(SQLite or Postgres<br/>listings, price history, runs)]
    DB --> S[Scoring engine<br/>scoring.py]
    S --> DB
    DB --> W[Dashboard<br/>FastAPI + HTMX]
    DB --> E[Email<br/>instant HOT + daily digest]
    SCH[APScheduler or<br/>GitHub Actions cron] --> Q
```

One run:

1. Builds one search per make and ZIP from `config.yaml`.
2. Each enabled source fetches its page for that search. The shared fetcher checks robots.txt
   first, waits 3 to 6 seconds between requests to the same site, backs off on 429 and 5xx, and
   stops the source for the run if the site blocks it.
3. Results are filtered (models, years, mileage, price), deduplicated across overlapping ZIP
   searches, and stored. Price changes go into price history. The same VIN on two sites is linked,
   and only the cheaper copy is scored.
4. Every active listing is scored, and listings not seen for 48 hours are marked removed.
5. New HOT leads are emailed in one message. A lead is never emailed again unless its price drops
   again.

## Quick start (local)

Needs Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/<your-account>/oc-car-leads.git
cd oc-car-leads
uv sync                      # installs everything, including dev tools
cp .env.example .env         # then edit .env: NOTIFY_TO and email settings
uv run leads scrape          # first run: fetch, store and score
uv run leads serve           # dashboard at http://localhost:8000, scheduler on
```

On Linux or WSL, `scripts/setup.sh` does all of that in one step:

```bash
curl -LO https://raw.githubusercontent.com/<upstream>/oc-car-leads/main/scripts/setup.sh
bash setup.sh <your-github-user>
```

`leads serve` also runs the schedule: a scrape every 2 hours and the digest at 8:00 AM
America/Los_Angeles. Use `--no-scheduler` to only show the dashboard.

### A free public URL for the dashboard

```bash
bash scripts/share.sh
```

It starts the dashboard if it is not running, sets a `DASHBOARD_PASSWORD` in `.env` if there is
none, and opens a free Cloudflare quick tunnel (no account). The terminal prints a
`https://<random>.trycloudflare.com` address; sign in with any username and that password. The
address changes each time the script starts and lasts while the window stays open. For a
permanent address, use a named Cloudflare Tunnel on your own domain.

## Quick start (Docker)

```bash
cp .env.example .env
docker compose up --build
```

The dashboard is at http://localhost:8000 and data is kept in the `leads-data` volume.
To use Postgres instead of SQLite, start the optional database too:

```bash
docker compose --profile postgres up --build
```

and set `DATABASE_URL=postgresql+psycopg://leads:leads@db:5432/leads` in `.env`.

## Commands

| Command | What it does |
| --- | --- |
| `leads scrape` | Fetch every enabled source, store, score. `--source cargurus` to run one. |
| `leads score` | Re-score everything, for example after changing weights. |
| `leads notify` | Email new HOT leads (one batched email). |
| `leads notify --digest` | Send the daily digest now. |
| `leads notify --test` | Send a sample email to check your email setup. |
| `leads run` | Scrape, score and send alerts once (for cron and GitHub Actions). |
| `leads serve` | Dashboard on port 8000, plus the scheduler. |
| `leads export --csv leads.csv` | Export leads to CSV (`--all` for every listing). |
| `leads sources` | List the registered source adapters. |
| `leads db upgrade` | Apply database migrations (every command also does this). |

## Configuration

Everything that is not a secret is in [`config.yaml`](config.yaml). Secrets stay in `.env`, which
git ignores. Every variable is documented in [`.env.example`](.env.example).

**Region.** Change `region.zips` and `region.radius_miles`. Searches run once per ZIP and the
overlap is deduplicated, keeping the sighting closest to one of your ZIPs.

**Makes and models.** Add makes to `search.makes`. For CarGurus also add the make's id under
`sources.cargurus.options.make_ids`. It is the `m` number in a CarGurus search URL (Toyota is
`m7`, so the URL is `/Cars/l-Used-Toyota-m7`). Narrow to models with `search.models`. "RAV4"
also matches "RAV4 Hybrid".

**Filters.** `year_min`, `year_max`, `mileage_max`, `price_min`, `price_max`, and `conditions`
(any of `new`, `used`, `cpo`).

**Scoring.** All weights and thresholds are under `scoring`:

| Signal | Default | Rule |
| --- | --- | --- |
| New listing | 20 | Listed within `new_listing_hours` (24): days on market when the source shows it, otherwise when we first saw it. |
| Price drop | 25 | Price below the last different recorded price. Half credit for any drop, full at `price_drop_full_pct` (10%). |
| Below market | 35 | At least `below_market_pct` (7%) under the median of comparables. Full at `below_market_full_pct` (20%). Needs `min_comparables` (3). |
| Great deal badge | 20 | The source rates the price great. |
| Good deal badge | 10 | The source rates the price good. |
| Private seller | 10 | Listed by a private seller. |

Comparables are listings in your own database with the same make and model, a model year within
`year_window` (1), and mileage within `mileage_band` (20,000). The total is capped at 100. Tiers:
HOT at 70, WARM at 45, WATCH at 25. Run `leads score` after changing any of this.

## Email setup

Set `NOTIFY_TO` in `.env` (comma-separated for several people), then pick one transport.

**Option 1: iCloud Mail over SMTP**

1. Turn on two-factor authentication for the Apple ID.
2. At [account.apple.com](https://account.apple.com), open Sign-In and Security, then
   App-Specific Passwords, and create one named `oc-car-leads`.
3. In `.env`:

```dotenv
EMAIL_PROVIDER=smtp
SMTP_HOST=smtp.mail.me.com
SMTP_PORT=587
SMTP_STARTTLS=true
SMTP_USER=you@icloud.com
SMTP_PASSWORD=the-app-specific-password
EMAIL_FROM=you@icloud.com
```

`SMTP_USER` is your full iCloud address and `EMAIL_FROM` must be that address (or an alias of it).

**Option 2: Resend or SendGrid**

Create an API key with the provider and verify a sending domain or address, then:

```dotenv
EMAIL_PROVIDER=resend          # or sendgrid
RESEND_API_KEY=re_...          # or SENDGRID_API_KEY=SG....
EMAIL_FROM=alerts@yourdomain.com
```

Check the setup with `uv run leads notify --test`. Credentials are only read from the
environment and are never written to the database, logs or dashboard (the Config page shows
secrets only as "set" or "not set").

## Adding a source

Write one adapter file in `src/oc_car_leads/sources/`, register it, enable it in `config.yaml`.
The fetcher, storage, scoring, dashboard and email do not change. Full guide with a template:
[docs/ADDING_A_SOURCE.md](docs/ADDING_A_SOURCE.md).

This is also how you swap page fetching for a licensed data API such as MarketCheck: an adapter
whose `search()` calls the API and returns `RawListing` objects.

## Running on GitHub Actions

`.github/workflows/scrape.yml` runs `leads run` every 2 hours and the digest each morning. It
commits nothing back to the repository, so it needs a database that outlives the runner:

1. Create a Postgres database (Neon, Supabase, or any host).
2. In the repository, open Settings, then Secrets and variables, then Actions, and add:
   `DATABASE_URL`, `NOTIFY_TO`, `EMAIL_PROVIDER`, `EMAIL_FROM`, and either the `SMTP_*` values
   or `RESEND_API_KEY` / `SENDGRID_API_KEY`.
3. Under Variables on the same page, add `ENABLE_SCRAPE` with the value `true`. Until then the
   schedule does nothing (so a fresh fork does not fail every 2 hours).
4. The workflow is a schedule plus a manual "Run workflow" button. GitHub may delay or skip
   scheduled runs on busy days, and pauses schedules in repositories with no activity for 60 days.

`ci.yml` runs lint (ruff), type checks (mypy) and tests (pytest) on every push and pull request.

## Troubleshooting

**A source shows "blocked" in Run history.** The site refused the request or did not let us read
its robots.txt. This tool does not get around blocks: there is no CAPTCHA solving, no proxy
rotation and no disguised browser identity. Options: try again later, reduce how often you run,
or use a licensed feed through a new adapter. Today Cars.com blocks automated access, so expect it
to show as blocked.

**A source shows "skipped".** robots.txt disallows that URL for this tool, so it was not
requested. CarGurus, for example, disallows its later result pages, so only the first page of each
search is read. Adding more ZIPs widens coverage instead.

**A source suddenly returns 0 listings.** The site changed its page. Save a fresh copy of the
page into `tests/fixtures/`, update the adapter's parser until its test passes, and keep the old
fixture test if the old format may come back. Adapters read the structured data sites embed for
search engines (JSON-LD and app state) rather than CSS classes, which change less often.

**Pages that need JavaScript.** Install the browser extra (`uv sync --extra browser` then
`uv run playwright install chromium`), set `fetch.playwright_fallback: true`, and set
`needs_javascript = True` on the adapter. The same robots.txt and rate limits apply.

**No emails.** Run `uv run leads notify --test`. A missing setting is named in the error. For
iCloud, the password must be an app-specific password, not the Apple ID password.

## Responsible use and terms of service

You are responsible for complying with each site's terms of use. Many listing sites restrict
automated access in their terms even where robots.txt allows a page. Use this tool for personal,
low-volume research, check the terms of every source you enable, and prefer a licensed data API
(for example MarketCheck) where you can: the adapter layer lets you swap one in without changing
anything else.

What the tool does to stay polite: it checks robots.txt before every fetch and skips disallowed
URLs, makes one request at a time per site with a 3 to 6 second randomized delay, backs off
exponentially on 429 and 5xx responses, stops a source for the run after repeated blocks, and
identifies itself honestly in the User-Agent. It does not solve CAPTCHAs, rotate proxies, or
disguise itself as a browser.

It stores only listing data a site shows publicly. It never stores private sellers' names, phone
numbers or email addresses. To contact a seller, open the listing link and use the site.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pre-commit install    # optional: run the checks on every commit
```

Tests use saved pages in `tests/fixtures/` and never touch the network.

## License

MIT
