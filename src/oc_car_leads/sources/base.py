"""The adapter contract every listing source implements, plus the plugin registry."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from typing import Any, ClassVar

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..fetch import PoliteClient
from ..models import RawListing, SearchQuery

_REGISTRY: dict[str, type[ListingSource]] = {}


class ListingSource(ABC):
    """One website or data feed. Subclasses build URLs and parse pages; fetching is shared."""

    name: ClassVar[str]
    needs_javascript: ClassVar[bool] = False

    def __init__(self, client: PoliteClient, options: dict[str, Any] | None = None) -> None:
        self.client = client
        self.options = options or {}

    @abstractmethod
    def build_urls(self, query: SearchQuery) -> list[str]:
        """The pages to fetch for one query. Must only be URLs robots.txt allows."""

    @abstractmethod
    def parse(self, html: str, query: SearchQuery, url: str) -> list[RawListing]:
        """Turn one fetched page into listings. Must not raise on unexpected markup."""

    def search(self, query: SearchQuery) -> list[RawListing]:
        listings: list[RawListing] = []
        for url in self.build_urls(query):
            if self.needs_javascript and self.client.config.playwright_fallback:
                page = self.client.get_rendered(url)
            else:
                page = self.client.get(url)
            listings.extend(self.parse(page.text, query, page.url))
        return listings


def register_source(cls: type[ListingSource]) -> type[ListingSource]:
    _REGISTRY[cls.name] = cls
    return cls


def available_sources() -> dict[str, type[ListingSource]]:
    return dict(_REGISTRY)


def get_source(name: str) -> type[ListingSource]:
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        known = ", ".join(sorted(_REGISTRY)) or "none"
        raise KeyError(f"unknown source {name!r}; registered: {known}") from exc


# Helpers adapters share -----------------------------------------------------------------


def iter_json_ld(html: str) -> Iterator[dict[str, Any]]:
    """Every JSON-LD object on the page in document order, flattening lists and @graph."""

    def walk(item: Any) -> Iterator[dict[str, Any]]:
        if isinstance(item, list):
            for child in item:
                yield from walk(child)
        elif isinstance(item, dict):
            yield item
            if "@graph" in item:
                yield from walk(item["@graph"])

    tree = HTMLParser(html)
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text(deep=True) or "")
        except json.JSONDecodeError:
            continue
        yield from walk(data)


def first(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def to_int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    digits = "".join(ch for ch in str(value) if ch.isdigit() or ch == ".")
    try:
        return int(float(digits)) if digits else None
    except ValueError:
        return None


def to_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


ParseHook = Callable[[str, SearchQuery, str], list[RawListing]]
