from datetime import timedelta

from oc_car_leads.config import ScoringConfig, TierThresholds
from oc_car_leads.scoring import (
    Comparable,
    ScoreInput,
    comparable_prices,
    is_comparable,
    score_listing,
    tier_for,
)
from tests.conftest import NOW

CFG = ScoringConfig()
OLD = NOW - timedelta(days=5)


def test_plain_listing_scores_zero() -> None:
    result = score_listing(
        ScoreInput(price=25000, previous_price=None, first_seen=OLD, now=NOW), CFG
    )
    assert result.score == 0 and result.tier is None and result.reasons == []


def test_new_listing_signal() -> None:
    result = score_listing(
        ScoreInput(price=25000, previous_price=None, first_seen=NOW - timedelta(hours=3), now=NOW),
        CFG,
    )
    assert result.score == 20 and "New listing" in result.reasons[0]


def test_price_drop_scales_to_full_weight() -> None:
    small = score_listing(ScoreInput(25000, 25500, OLD, NOW), CFG)
    big = score_listing(ScoreInput(22000, 25000, OLD, NOW), CFG)
    assert 0 < small.score < big.score == 25
    assert big.price_drop_pct == 12.0


def test_below_market_needs_enough_comparables() -> None:
    few = score_listing(ScoreInput(20000, None, OLD, NOW, comparable_prices=[25000, 26000]), CFG)
    assert few.below_market_pct is None
    many = score_listing(
        ScoreInput(20000, None, OLD, NOW, comparable_prices=[25000, 25000, 26000, 24000]), CFG
    )
    assert many.comparable_median == 25000 and many.below_market_pct == 20.0
    assert many.score == 35


def test_above_threshold_gets_partial_below_market_credit() -> None:
    result = score_listing(ScoreInput(23000, None, OLD, NOW, comparable_prices=[25000] * 5), CFG)
    assert result.below_market_pct == 8.0
    assert 17 <= result.score < 35


def test_badges_and_private_seller() -> None:
    great = score_listing(ScoreInput(25000, None, OLD, NOW, deal_badge="great"), CFG)
    good = score_listing(ScoreInput(25000, None, OLD, NOW, deal_badge="good"), CFG)
    private = score_listing(ScoreInput(25000, None, OLD, NOW, seller_type="private"), CFG)
    assert (great.score, good.score, private.score) == (20, 10, 10)


def test_everything_caps_at_100_and_is_hot() -> None:
    result = score_listing(
        ScoreInput(
            18000,
            21000,
            NOW - timedelta(hours=1),
            NOW,
            comparable_prices=[25000] * 6,
            deal_badge="great",
            seller_type="private",
        ),
        CFG,
    )
    assert result.score == 100 and result.tier == "HOT"


def test_tiers_follow_thresholds() -> None:
    tiers = TierThresholds(hot=70, warm=45, watch=25)
    assert [tier_for(s, tiers) for s in (70, 69, 45, 25, 24)] == [
        "HOT",
        "WARM",
        "WARM",
        "WATCH",
        None,
    ]


def test_comparables_match_model_year_and_mileage_band() -> None:
    target = Comparable("Toyota", "Camry", 2020, 40000, 20000)
    others = [
        Comparable("Toyota", "Camry", 2021, 45000, 21000),
        Comparable("toyota", "camry", 2019, 30000, 19000),
        Comparable("Toyota", "Camry", 2017, 40000, 15000),  # year too far
        Comparable("Toyota", "Camry", 2020, 90000, 14000),  # mileage too far
        Comparable("Toyota", "Corolla", 2020, 40000, 17000),  # other model
        Comparable("Toyota", "Camry", 2020, 40000, None),  # no price
        target,
    ]
    assert comparable_prices(target, others, 1, 20000) == [21000, 19000]
    assert not is_comparable(Comparable(None, "Camry", 2020, 1, 1), target, 1, 20000)


def test_days_on_market_overrides_first_seen() -> None:
    first_run = ScoreInput(25000, None, NOW, NOW, days_on_market=40)
    assert score_listing(first_run, CFG).score == 0
    fresh = ScoreInput(25000, None, OLD, NOW, days_on_market=0)
    assert score_listing(fresh, CFG).score == 20
