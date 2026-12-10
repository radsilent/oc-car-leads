from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext

from oc_car_leads.config import Settings
from oc_car_leads.db import Base, ListingRow, SessionFactory, make_engine, session_scope
from tests.conftest import NOW


def test_migrations_match_the_models(settings: Settings, factory: SessionFactory) -> None:
    engine = make_engine(settings.database_url)
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_round_trip_keeps_timezones(factory: SessionFactory) -> None:
    with session_scope(factory) as s:
        s.add(
            ListingRow(
                source="t",
                source_listing_id="1",
                url="u",
                first_seen=NOW,
                last_seen=NOW,
                seller_type="dealer",
                status="active",
                lead_score=0,
                deal_reasons=[],
                lead_status="New",
                notes="",
            )
        )
    with session_scope(factory) as s:
        row = s.query(ListingRow).one()
        assert row.first_seen == NOW and row.first_seen.tzinfo is not None
