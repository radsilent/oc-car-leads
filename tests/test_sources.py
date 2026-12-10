import pytest

from oc_car_leads.models import DealBadge, SearchQuery, SellerType
from oc_car_leads.sources import available_sources, get_source
from oc_car_leads.sources.cargurus import CarGurusSource
from oc_car_leads.sources.cars_com import CarsComSource
from tests.conftest import fixture_text, make_client, site_handler

QUERY = SearchQuery(make="Toyota", zip="92618", radius_miles=25)


def _cargurus() -> CarGurusSource:
    return CarGurusSource(make_client(site_handler), {"make_ids": {"toyota": "m7"}})


def test_registry_has_both_sources() -> None:
    assert {"cargurus", "cars_com"} <= set(available_sources())
    assert get_source("cargurus") is CarGurusSource
    with pytest.raises(KeyError):
        get_source("nope")


def test_cargurus_urls_are_first_page_only() -> None:
    urls = _cargurus().build_urls(QUERY)
    assert urls == ["https://www.cargurus.com/Cars/l-Used-Toyota-m7?zip=92618&distance=25"]
    assert all("page=" not in u for u in urls)


def test_cargurus_unknown_make_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="make_ids"):
        _cargurus().build_urls(SearchQuery(make="Honda", zip="92618"))


def test_cargurus_parses_embedded_state() -> None:
    listings = _cargurus().parse(fixture_text("cargurus_toyota_92618.html"), QUERY, "u")
    assert len(listings) == 6
    rav4 = listings[0]
    assert rav4.source_listing_id == "454339838"
    assert rav4.vin == "2T3UWRFV7RW198608"
    assert (rav4.year, rav4.make, rav4.model) == (2024, "Toyota", "RAV4 Hybrid")
    assert rav4.price == 30225 and rav4.mileage == 71846
    assert rav4.deal_badge is DealBadge.GOOD
    assert rav4.market_estimate == 30818
    assert rav4.seller_type is SellerType.DEALER and rav4.seller_name == "Norwalk Toyota"
    assert rav4.url == "https://www.cargurus.com/details/454339838"
    assert rav4.condition == "cpo"
    assert rav4.search_zip == "92618"


def test_private_seller_details_are_not_stored() -> None:
    listings = _cargurus().parse(fixture_text("cargurus_toyota_92618.html"), QUERY, "u")
    private = next(item for item in listings if item.source_listing_id == "999000111")
    assert private.seller_type is SellerType.PRIVATE
    assert private.seller_name is None
    assert "555" not in private.model_dump_json()


def test_cargurus_json_ld_fallback() -> None:
    listings = _cargurus().parse(fixture_text("cargurus_jsonld_only.html"), QUERY, "u")
    assert len(listings) == 1
    item = listings[0]
    assert (item.price, item.mileage, item.year, item.model) == (30225, 71846, 2024, "RAV4 Hybrid")
    assert item.seller_name == "Norwalk Toyota" and item.condition == "used"


def test_cargurus_garbage_page_yields_nothing() -> None:
    assert _cargurus().parse("<html>maintenance</html>", QUERY, "u") == []


def test_cars_com_parses_schema_org_cars() -> None:
    source = CarsComSource(make_client(site_handler))
    listings = source.parse(fixture_text("cars_com_results.html"), QUERY, "u")
    assert [item.model for item in listings] == ["Camry", "Tacoma"]
    camry, tacoma = listings
    assert camry.price == 24995 and camry.seller_type is SellerType.DEALER
    assert tacoma.source_listing_id == "a1b2c3d4-0002"
    assert tacoma.seller_name is None and tacoma.seller_type is SellerType.UNKNOWN


def test_cars_com_url_carries_filters() -> None:
    source = CarsComSource(make_client(site_handler))
    query = SearchQuery(make="Toyota", models=["RAV4"], zip="92618", price_max=30000)
    (url,) = source.build_urls(query)
    assert (
        "zip=92618" in url and "models%5B%5D=toyota-rav4" in url and "list_price_max=30000" in url
    )
