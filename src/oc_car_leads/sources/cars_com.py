"""Cars.com adapter.

Requests Cars.com's public search results page and reads the schema.org JSON-LD
vehicles it embeds. Cars.com sits behind Cloudflare bot protection: when it
refuses our honest User-Agent (or does not let us read robots.txt), the shared
client raises SourceBlocked and the run records a clean skip. We do not try to
get around that. A licensed feed can replace this adapter without touching the
rest of the app (see docs/ADDING_A_SOURCE.md).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from ..models import RawListing, SearchQuery, SellerType
from .base import ListingSource, first, iter_json_ld, register_source, to_int

BASE = "https://www.cars.com"
_STOCK = {"new": "new", "used": "used", "cpo": "cpo"}
_VEHICLE_TYPES = {"Car", "Vehicle", "Product"}


@register_source
class CarsComSource(ListingSource):
    name = "cars_com"

    def build_urls(self, query: SearchQuery) -> list[str]:
        params: list[tuple[str, str | int]] = [
            ("makes[]", query.make.lower()),
            ("maximum_distance", query.radius_miles),
            ("zip", query.zip),
            ("sort", "listed_at_desc"),
        ]
        stock = [_STOCK[c] for c in query.conditions if c in _STOCK]
        params.append(("stock_type", stock[0] if len(stock) == 1 else "all"))
        for model in query.models:
            params.append(("models[]", f"{query.make.lower()}-{model.lower().replace(' ', '_')}"))
        if query.price_max:
            params.append(("list_price_max", query.price_max))
        if query.year_min:
            params.append(("year_min", query.year_min))
        return [f"{BASE}/shopping/results/?{urlencode(params)}"]

    def parse(self, html: str, query: SearchQuery, url: str) -> list[RawListing]:
        out: list[RawListing] = []
        for item in iter_json_ld(html):
            if item.get("@type") not in _VEHICLE_TYPES:
                continue
            listing = self._from_vehicle(item, query)
            if listing:
                out.append(listing)
        return out

    def _from_vehicle(self, item: dict[str, Any], query: SearchQuery) -> RawListing | None:
        offer = item.get("offers") or {}
        if isinstance(offer, list):
            offer = offer[0] if offer else {}
        url = first(offer.get("url"), item.get("url"))
        listing_id = first(item.get("sku"), item.get("productID"))
        if not listing_id and url:
            listing_id = str(url).rstrip("/").rsplit("/", 1)[-1]
        if not listing_id:
            return None
        seller = offer.get("seller") or {}
        address = seller.get("address") or {}
        is_dealer = seller.get("@type") in {"AutoDealer", "Organization", "AutomotiveBusiness"}
        brand = item.get("brand")
        make = brand.get("name") if isinstance(brand, dict) else brand
        condition = str(item.get("itemCondition", "")).rsplit("/", 1)[-1]
        return RawListing(
            source=self.name,
            source_listing_id=str(listing_id),
            url=str(url) if url else f"{BASE}/vehicledetail/{listing_id}/",
            vin=item.get("vehicleIdentificationNumber"),
            year=to_int(item.get("vehicleModelDate") or item.get("modelDate")),
            make=make or query.make,
            model=item.get("model"),
            trim=item.get("vehicleConfiguration"),
            mileage=to_int((item.get("mileageFromOdometer") or {}).get("value")),
            price=to_int(offer.get("price")),
            condition={"UsedCondition": "used", "NewCondition": "new"}.get(condition),
            seller_name=seller.get("name") if is_dealer else None,
            seller_type=SellerType.DEALER if is_dealer else SellerType.UNKNOWN,
            city=address.get("addressLocality"),
            state=address.get("addressRegion"),
            zip=address.get("postalCode"),
            photo_url=item.get("image") if isinstance(item.get("image"), str) else None,
            search_zip=query.zip,
        )
