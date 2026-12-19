"""REST client against the fake API."""

import httpx
import pytest

from edgewise.client import AuthRequired, order_price, order_side, parse_order
from tests.conftest import market


def test_markets_follow_pagination(fake):
    """Every page is fetched until the cursor is empty."""
    fake.page_size = 2
    fake.markets["SER"] = [market(f"SER-{i}", 0.3, 0.32) for i in range(5)]
    with fake.client() as c:
        ms = c.markets("SER")
    assert [m.ticker for m in ms] == [f"SER-{i}" for i in range(5)]
    assert ms[0].yes_bid == 0.3 and ms[0].series == "SER"


def test_reads_retry_on_rate_limit(fake):
    """A 429 is retried, then the real answer is returned."""
    calls = {"n": 0}
    inner = fake.handler

    def flaky(req):
        """Rate-limit the first two calls."""
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] < 3 else inner(req)

    from edgewise.client import KalshiClient
    from tests.conftest import BASE
    with KalshiClient(None, base_url=BASE, transport=httpx.MockTransport(flaky), sleep=lambda s: None) as c:
        assert c.market("X-1").ticker == "X-1"
    assert calls["n"] == 3


def test_signed_endpoints_need_credentials(fake):
    """Portfolio calls without a key fail fast, before any request."""
    with fake.client() as c:
        with pytest.raises(AuthRequired):
            c.balance()
    assert not fake.requests


def test_buying_no_is_a_yes_ask_at_complement(fake, creds):
    """A NO buy at 0.30 is sent as a YES-leg ask at 0.70, signed."""
    with fake.client(creds) as c:
        r = c.place_order("T-1", "no", 5, 0.30)
    body = fake.posted[0]
    assert body["side"] == "ask" and body["price"] == "0.7000" and body["count"] == "5.00"
    assert r.filled == 5 and r.avg_price == 0.3 and r.fee == 0.05
    assert "KALSHI-ACCESS-SIGNATURE" in fake.requests[-1].headers


def test_place_order_validates_inputs(fake, creds):
    """Bad sizes and prices never reach the exchange."""
    with fake.client(creds) as c:
        with pytest.raises(ValueError):
            c.place_order("T", "yes", 0, 0.5)
        with pytest.raises(ValueError):
            c.place_order("T", "yes", 1, 1.0)
    assert not fake.posted


def test_order_helpers():
    """Order objects normalise to our side's price and fees."""
    o = {"order_id": "x", "status": "resting", "fill_count_fp": "2", "remaining_count_fp": "3",
         "average_fill_price": "0.25", "taker_fees_dollars": "0.02", "maker_fees_dollars": "0.01",
         "book_side": "ask", "yes_price_dollars": "0.25"}
    r = parse_order(o, "no")
    assert (r.filled, r.remaining, r.avg_price, r.fee) == (2, 3, 0.75, 0.03)
    assert order_side(o) == "no" and order_price(o, "no") == 0.75
