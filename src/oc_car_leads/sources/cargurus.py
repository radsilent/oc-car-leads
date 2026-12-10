"""CarGurus adapter.

Fetches CarGurus' public search landing pages (for example
/Cars/l-Used-Toyota-m7?zip=92618&distance=25), first page only: its robots.txt
disallows the ``page=`` parameter on these paths, so we never request page 2.

Data comes from structured data the page already embeds: the
``window.__remixContext`` state (which carries the deal rating and CarGurus'
market estimate) and, as a fallback, the schema.org JSON-LD item list.
Private sellers' names and phone numbers are never read into a listing.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlencode

from ..models import DealBadge, RawListing, SearchQuery, SellerType
from .base import ListingSource, first, iter_json_ld, register_source, to_float, to_int

BASE = "https://www.cargurus.com"
_REMIX_MARKER = "window.__remixContext = "
_DEAL = {
    "GREAT_PRICE": DealBadge.GREAT,
    "GOOD_PRICE": DealBadge.GOOD,
    "FAIR_PRICE": DealBadge.FAIR,
    "HIGH_PRICE": DealBadge.HIGH,
    "OVERPRICED": DealBadge.OVERPRICED,
}
_CONDITION = {"NEW": "new", "USED": "used", "CPO": "cpo"}


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text.strip()).strip("-")


@register_source
class CarGurusSource(ListingSource):
    name = "cargurus"

    def build_urls(self, query: SearchQuery) -> list[str]:
        make_ids: dict[str, str] = {
            k.lower(): str(v) for k, v in self.options.get("make_ids", {"toyota": "m7"}).items()
        }
        make_id = make_ids.get(query.make.lower())
        if not make_id:
            raise ValueError(
                f"no CarGurus make id for {query.make!r}; add it under "
                "sources.cargurus.options.make_ids in config.yaml"
            )
        params = urlencode({"zip": query.zip, "distance": query.radius_miles})
        make = _slug(query.make)
        urls: list[str] = []
        if {"used", "cpo"} & set(query.conditions):
            urls.append(f"{BASE}/Cars/l-Used-{make}-{make_id}?{params}")
        if "new" in query.conditions:
            urls.append(f"{BASE}/Cars/new/nl-New-{make}-{make_id}?{params}")
        return urls

    def parse(self, html: str, query: SearchQuery, url: str) -> list[RawListing]:
        tiles = self._remix_tiles(html)
        if tiles:
            listings = [self._from_tile(t, query) for t in tiles]
        else:
            listings = self._from_json_ld(html, query)
        return [listing for listing in listings if listing is not None]

    # Embedded app state -------------------------------------------------------------------

    @staticmethod
    def _remix_tiles(html: str) -> list[dict[str, Any]]:
        start = html.find(_REMIX_MARKER)
        if start < 0:
            return []
        try:
            ctx, _ = json.JSONDecoder().raw_decode(html, start + len(_REMIX_MARKER))
        except json.JSONDecodeError:
            return []
        found: list[dict[str, Any]] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                data = node.get("data")
                is_listing = str(node.get("type", "")).startswith("LISTING_")
                if is_listing and isinstance(data, dict) and data.get("id"):
                    found.append(data)
                    return
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(ctx)
        return found

    def _from_tile(self, tile: dict[str, Any], query: SearchQuery) -> RawListing | None:
        listing_id = str(tile.get("id") or "")
        if not listing_id:
            return None
        onto = tile.get("ontologyDto") or {}
        price = tile.get("priceDto") or {}
        seller = tile.get("sellerDto") or {}
        picture = tile.get("pictureData") or {}
        seller_type = (
            SellerType.DEALER
            if str(seller.get("sellerType", "")).upper() == "DEALER"
            else SellerType.PRIVATE
            if str(seller.get("sellerType", "")).upper() in {"PRIVATE", "PRIVATE_SELLER", "P2P"}
            else SellerType.UNKNOWN
        )
        return RawListing(
            source=self.name,
            source_listing_id=listing_id,
            url=f"{BASE}/details/{listing_id}",
            vin=tile.get("vin") or None,
            year=to_int(onto.get("carYear")),
            make=onto.get("makeName") or query.make,
            model=onto.get("modelName"),
            trim=onto.get("trimName"),
            mileage=to_int(tile.get("mileage")),
            price=to_int(first(price.get("current"), price.get("basePrice"))),
            condition=_CONDITION.get(str(tile.get("condition", "")).upper()),
            # A dealer is a business; a private seller is a person whose name we do not keep.
            seller_name=seller.get("serviceProviderName")
            if seller_type is SellerType.DEALER
            else None,
            seller_type=seller_type,
            city=seller.get("city"),
            state=seller.get("region"),
            zip=seller.get("postalCode"),
            distance_miles=to_float(tile.get("distance")),
            deal_badge=_DEAL.get(str(tile.get("dealRating", "")).upper()),
            market_estimate=to_int(first(price.get("expected"), tile.get("imvPrice"))),
            days_on_market=to_int(tile.get("daysOnMarket")),
            photo_url=picture.get("url"),
            search_zip=query.zip,
        )

    # schema.org fallback --------------------------------------------------------------------

    def _from_json_ld(self, html: str, query: SearchQuery) -> list[RawListing | None]:
        out: list[RawListing | None] = []
        for item in iter_json_ld(html):
            if item.get("@type") != "ItemList":
                continue
            for element in item.get("itemListElement") or []:
                vehicle = element.get("item") or {}
                offer = vehicle.get("offers") or {}
                seller = offer.get("seller") or {}
                address = seller.get("address") or {}
                listing_id = str(vehicle.get("sku") or "")
                if not listing_id:
                    continue
                is_dealer = seller.get("@type") == "AutoDealer"
                condition = str(vehicle.get("itemCondition", "")).rsplit("/", 1)[-1]
                out.append(
                    RawListing(
                        source=self.name,
                        source_listing_id=listing_id,
                        url=offer.get("url")
                        or element.get("url")
                        or f"{BASE}/details/{listing_id}",
                        vin=vehicle.get("vehicleIdentificationNumber"),
                        year=to_int(vehicle.get("vehicleModelDate")),
                        make=(vehicle.get("brand") or {}).get("name") or query.make,
                        model=vehicle.get("model"),
                        trim=vehicle.get("vehicleConfiguration"),
                        mileage=to_int((vehicle.get("mileageFromOdometer") or {}).get("value")),
                        price=to_int(offer.get("price")),
                        condition={"UsedCondition": "used", "NewCondition": "new"}.get(condition),
                        seller_name=seller.get("name") if is_dealer else None,
                        seller_type=SellerType.DEALER if is_dealer else SellerType.UNKNOWN,
                        city=address.get("addressLocality"),
                        state=address.get("addressRegion"),
                        zip=address.get("postalCode"),
                        photo_url=vehicle.get("image"),
                        search_zip=query.zip,
                    )
                )
        return out
