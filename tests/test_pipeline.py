from datetime import timedelta

from sqlalchemy import select

from oc_car_leads.config import AppConfig
from oc_car_leads.db import ListingRow, RunRow, SessionFactory, session_scope
from oc_car_leads.models import RawListing, SearchQuery, SellerType
from oc_car_leads.pipeline import (
    build_queries,
    dedupe_raw,
    link_duplicates,
    mark_removed,
    matches_query,
    run_scrape,
    score_all,
    upsert_listings,
)
from tests.conftest import NOW, make_client, site_handler


def raw(listing_id: str, **kw: object) -> RawListing:
    base: dict[str, object] = {
        "source": "cargurus", "source_listing_id": listing_id, "url": f"https://x.test/{listing_id}",
        "make": "Toyota", "model": "Camry", "year": 2020, "mileage": 40000, "price": 20000,
    }  # fmt: skip
    base.update(kw)
    return RawListing.model_validate(base)


def test_build_queries_one_per_make_and_zip(cfg: AppConfig) -> None:
    queries = build_queries(cfg)
    assert [(q.make, q.zip) for q in queries] == [("Toyota", "92618"), ("Toyota", "92805")]


def test_matches_query_filters() -> None:
    q = SearchQuery(make="Toyota", models=["RAV4"], zip="92618", year_min=2020, price_max=30000)
    assert matches_query(raw("1", model="RAV4 Hybrid", year=2022, price=29000), q)
    assert not matches_query(raw("2", model="Camry"), q)
    assert not matches_query(raw("3", model="RAV4", year=2018), q)
    assert not matches_query(raw("4", model="RAV4", year=2022, price=31000), q)
    assert not matches_query(raw("5", model="RAV4", year=2022, make="Honda"), q)


def test_dedupe_keeps_the_closest_sighting() -> None:
    far = raw("1", distance_miles=20.0, search_zip="92805")
    near = raw("1", distance_miles=4.0, search_zip="92618")
    other = raw("2")
    result = dedupe_raw([far, near, other])
    assert len(result) == 2
    assert next(r for r in result if r.source_listing_id == "1").search_zip == "92618"


def test_upsert_tracks_price_history_and_drops(factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        stats = upsert_listings(s, [raw("1", price=20000)], NOW - timedelta(days=2))
        assert (stats.new, stats.price_drops) == (1, 0)
    with session_scope(factory) as s:
        stats = upsert_listings(s, [raw("1", price=18500)], NOW)
        assert (stats.new, stats.price_drops) == (0, 1)
    with session_scope(factory) as s:
        row = s.scalars(select(ListingRow)).one()
        assert [p.price for p in row.prices] == [20000, 18500]
        assert row.first_seen == NOW - timedelta(days=2) and row.last_seen == NOW


def test_same_vin_across_sites_links_to_cheapest(factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        upsert_listings(
            s,
            [
                raw("a", vin="VIN0000000000001", price=21000),
                raw("b", source="cars_com", vin="vin0000000000001", price=20500),
            ],
            NOW,
        )
        link_duplicates(s)
    with session_scope(factory) as s:
        rows = {r.source: r for r in s.scalars(select(ListingRow))}
        assert rows["cars_com"].duplicate_of_id is None
        assert rows["cargurus"].duplicate_of_id == rows["cars_com"].id


def test_listings_not_seen_are_marked_removed(factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        upsert_listings(s, [raw("old")], NOW - timedelta(days=5))
        upsert_listings(s, [raw("fresh")], NOW)
        assert mark_removed(s, NOW, 48) == 1


def test_score_all_finds_below_market_lead(cfg: AppConfig, factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        old = NOW - timedelta(days=3)
        upsert_listings(s, [raw(str(i), price=25000) for i in range(5)], old)
        upsert_listings(s, [raw("deal", price=19000, seller_type=SellerType.PRIVATE)], old)
        counts = score_all(s, cfg, NOW)
        deal = s.scalars(select(ListingRow).where(ListingRow.source_listing_id == "deal")).one()
        assert deal.below_market_pct == 24.0
        assert deal.lead_tier == "WARM" and deal.lead_score == 45
        assert counts["WARM"] == 1


def test_run_scrape_records_blocked_source_and_keeps_going(
    cfg: AppConfig, factory: SessionFactory
) -> None:
    run_id = run_scrape(cfg, factory, client=make_client(site_handler), now=NOW)
    with session_scope(factory) as s:
        run = s.get(RunRow, run_id)
        assert run is not None
        assert run.status == "partial"
        assert run.source_stats["cargurus"]["status"] == "ok"
        assert run.source_stats["cars_com"]["status"] == "blocked"
        assert any("cars_com" in e for e in run.errors)
        # Both ZIPs return the same page: six unique listings, not twelve.
        assert run.listings_seen == 6 and run.new_listings == 6
        assert s.scalars(select(ListingRow)).all()
