from oc_car_leads.robots import RobotsRules
from tests.conftest import fixture_text

UA = "oc-car-leads/0.1 (test)"


def test_cargurus_rules_allow_first_page_only() -> None:
    rules = RobotsRules(fixture_text("cargurus_robots.txt"), UA)
    assert rules.can_fetch("https://www.cargurus.com/Cars/l-Used-Toyota-m7?zip=92618&distance=25")
    assert not rules.can_fetch("https://www.cargurus.com/Cars/l-Used-Toyota-m7?zip=92618&page=2")
    assert not rules.can_fetch("https://www.cargurus.com/Cars/inventorylisting/viewDetails.action")
    assert not rules.can_fetch("https://www.cargurus.com/search?q=toyota")
    assert rules.can_fetch("https://www.cargurus.com/search/resource/x")


def test_specific_group_wins_and_dollar_anchor() -> None:
    text = "User-agent: *\nDisallow: /\n\nUser-agent: oc-car-leads\nDisallow: /private$\nAllow: /\n"
    rules = RobotsRules(text, UA)
    assert rules.can_fetch("https://x.test/anything")
    assert not rules.can_fetch("https://x.test/private")
    assert rules.can_fetch("https://x.test/private/more")


def test_empty_disallow_and_tie_goes_to_allow() -> None:
    assert RobotsRules("User-agent: *\nDisallow:\n", UA).can_fetch("https://x.test/a")
    rules = RobotsRules("User-agent: *\nDisallow: /a\nAllow: /a\n", UA)
    assert rules.can_fetch("https://x.test/a")
