import httpx
import pytest

from oc_car_leads.config import FetchConfig
from oc_car_leads.fetch import Disallowed, PoliteClient, SourceBlocked, looks_blocked
from tests.conftest import fixture_text, make_client


def test_blocked_robots_stops_the_source() -> None:
    client = make_client(lambda r: httpx.Response(403, text=fixture_text("cloudflare_block.html")))
    with pytest.raises(SourceBlocked):
        client.get("https://www.cars.com/shopping/results/?zip=92618")


def test_disallowed_url_is_never_requested() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /private\n")

    client = make_client(handler)
    with pytest.raises(Disallowed):
        client.get("https://x.test/private/page")
    assert seen == ["/robots.txt"]


def test_retries_on_429_then_succeeds() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] == 1 else httpx.Response(200, text="ok")

    assert make_client(handler).get("https://x.test/page").text == "ok"
    assert calls["n"] == 2


def test_rate_limit_waits_between_requests_to_one_host() -> None:
    waits: list[float] = []
    clock = iter([0.0, 0.0, 1.0, 1.0, 1.5, 1.5, 2.0, 2.0])
    client = PoliteClient(
        FetchConfig(min_delay_seconds=3, max_delay_seconds=3),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="User-agent: *\n")),
        sleep=waits.append,
        clock=lambda: next(clock),
    )
    client.get("https://x.test/a")
    client.get("https://x.test/b")
    assert waits and all(w > 0 for w in waits)


def test_block_detection_ignores_ordinary_captcha_mentions() -> None:
    assert looks_blocked(403, "")
    assert looks_blocked(200, fixture_text("cloudflare_block.html"))
    assert not looks_blocked(200, "<script src='recaptcha.js'></script> Captcha settings")


def test_repeated_blocks_stop_the_host() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\n")
        return httpx.Response(403)

    client = make_client(
        handler, FetchConfig(min_delay_seconds=0, max_delay_seconds=0, max_blocks_per_source=1)
    )
    with pytest.raises(SourceBlocked):
        client.get("https://x.test/a")
    with pytest.raises(SourceBlocked, match="earlier in this run"):
        client.get("https://x.test/b")
