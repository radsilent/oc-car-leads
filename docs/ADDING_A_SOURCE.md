# Adding a source

A source is one Python file in `src/oc_car_leads/sources/`. It turns a `SearchQuery` (one make
around one ZIP) into `RawListing` objects. Fetching, robots.txt, rate limits, storage, dedupe,
scoring, the dashboard and email are shared, so an adapter only builds URLs and parses pages.

## 1. Check you may fetch it

- Read the site's terms of use. If they forbid automated access, use a licensed feed instead
  (step 5).
- Read its `robots.txt`. The shared client enforces it anyway (it skips disallowed URLs), but
  knowing the rules up front tells you which pages to build. Many sites disallow paging, for
  example.
- Prefer pages that embed structured data: schema.org JSON-LD (`<script type="application/ld+json">`)
  or the app state a page ships for its own JavaScript. They change far less often than CSS classes.

## 2. Save a fixture

Save one real results page into `tests/fixtures/<source>_<what>.html`. Trim it to a few listings
and remove phone numbers or anything personal. Tests run only against fixtures, never the network.

## 3. Write the adapter

```python
# src/oc_car_leads/sources/example_site.py
from __future__ import annotations

from urllib.parse import urlencode

from ..models import RawListing, SearchQuery, SellerType
from .base import ListingSource, iter_json_ld, register_source, to_int


@register_source
class ExampleSiteSource(ListingSource):
    name = "example_site"  # the key used in config.yaml
    needs_javascript = False  # True only if the data is not in the HTML

    def build_urls(self, query: SearchQuery) -> list[str]:
        params = urlencode({"make": query.make, "zip": query.zip, "radius": query.radius_miles})
        return [f"https://www.example.com/cars?{params}"]

    def parse(self, html: str, query: SearchQuery, url: str) -> list[RawListing]:
        out = []
        for item in iter_json_ld(html):
            if item.get("@type") != "Car":
                continue
            offer = item.get("offers") or {}
            out.append(
                RawListing(
                    source=self.name,
                    source_listing_id=str(item["sku"]),
                    url=offer.get("url") or url,
                    vin=item.get("vehicleIdentificationNumber"),
                    year=to_int(item.get("vehicleModelDate")),
                    make=query.make,
                    model=item.get("model"),
                    price=to_int(offer.get("price")),
                    mileage=to_int((item.get("mileageFromOdometer") or {}).get("value")),
                    seller_type=SellerType.DEALER,
                    search_zip=query.zip,
                )
            )
        return out
```

Rules every adapter follows:

- `parse` never raises on odd markup. Skip what you cannot read and return the rest.
- Never put a private seller's name, phone number or email into a `RawListing`. Dealers are
  businesses, so a dealer name is fine. Leave `seller_name` empty for private sellers.
- `source_listing_id` must be stable for the same listing across runs.
- Fill `vin` whenever the page shows it: that is how the same car on two sites is matched.
- Do not add delays, retries, proxies or header tricks. The shared client handles politeness,
  and getting around a block is out of scope for this project.

## 4. Register, configure, test

Import the module in `src/oc_car_leads/sources/__init__.py`:

```python
from . import cargurus, cars_com, example_site
```

Enable it in `config.yaml`:

```yaml
sources:
  example_site:
    enabled: true
    options: {}
```

Add tests next to `tests/test_sources.py` that parse your fixture and check the fields. Then run
`uv run pytest`, and `uv run leads scrape --source example_site` once by hand.

## 5. A licensed API instead of pages

Override `search()` instead of `build_urls()`/`parse()`, call the API with a key from the
environment, and map each result to a `RawListing`. For example, a MarketCheck adapter would read
`MARKETCHECK_API_KEY`, call its inventory search with the query's make, ZIP and radius, and return
the listings. Nothing else in the app changes.
