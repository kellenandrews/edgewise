"""The illustrative toy strategy."""

import pytest

from edgewise.book import OrderBook
from edgewise.models import Market
from edgewise.strategies.example import ThresholdToy
from edgewise.strategy import Context, Strategy, load_strategy
from tests.conftest import NOW_MS


def _book(yes_bid: str, no_bid: str) -> OrderBook:
    b = OrderBook()
    b.load_snapshot([[yes_bid, "50"]], [[no_bid, "40"]], 0)
    return b


def test_loads_by_spec_with_params():
    """The plug-in loader builds the class with keyword params."""
    s = load_strategy("edgewise.strategies.example:ThresholdToy", {"series": "SER1,SER2"})
    assert isinstance(s, Strategy) and s.series() == ["SER1", "SER2"]


def test_loader_rejects_non_strategies():
    """Specs that are malformed or point at the wrong type fail loudly."""
    with pytest.raises(ValueError):
        load_strategy("no_colon")
    with pytest.raises(TypeError):
        load_strategy("edgewise.book:OrderBook")


def test_select_skips_one_sided_and_closing_markets():
    """Only two-sided markets far enough from close are evaluated."""
    toy = ThresholdToy(series=["X"])
    ctx = Context(now_ms=NOW_MS)
    keep = Market("X-1", yes_bid=0.3, yes_ask=0.32, close_ms=NOW_MS + 3_600_000)
    soon = Market("X-2", yes_bid=0.3, yes_ask=0.32, close_ms=NOW_MS + 60_000)
    empty = Market("X-3", yes_bid=None, yes_ask=0.32, close_ms=NOW_MS + 3_600_000)
    assert toy.select_markets([keep, soon, empty], ctx) == [keep]


def test_take_signal_when_cheap_and_tight():
    """A cheap ask with a tight spread produces one take at the ask."""
    toy = ThresholdToy(series=["X"], max_price=0.40, max_spread=0.05)
    sigs = toy.evaluate(Market("X-1"), _book("0.33", "0.65"), Context(NOW_MS))
    assert len(sigs) == 1 and sigs[0].kind == "take" and sigs[0].limit_price == 0.35


def test_no_signal_when_expensive_or_wide():
    """Asks above the threshold or wide spreads are ignored."""
    toy = ThresholdToy(series=["X"], max_price=0.40, max_spread=0.05)
    assert toy.evaluate(Market("X-1"), _book("0.48", "0.50"), Context(NOW_MS)) == []
    assert toy.evaluate(Market("X-1"), _book("0.20", "0.65"), Context(NOW_MS)) == []


def test_rest_mode_and_wants():
    """In rest mode it bids at max_price and only keeps its own side."""
    toy = ThresholdToy(series=["X"], side="no", max_price=0.40, rest=True)
    sigs = toy.evaluate(Market("X-1"), _book("0.53", "0.45"), Context(NOW_MS))
    assert sigs[0].kind == "rest" and sigs[0].side == "no" and sigs[0].limit_price == 0.40
    assert toy.wants("X-1", "no", Context(NOW_MS)) and not toy.wants("X-1", "yes", Context(NOW_MS))


def test_rejects_bad_config():
    """Invalid sides and prices are refused at construction."""
    with pytest.raises(ValueError):
        ThresholdToy(side="maybe")
    with pytest.raises(ValueError):
        ThresholdToy(max_price=1.5)
