"""Order-book model."""

from edgewise.book import OrderBook


def test_yes_ask_is_one_minus_best_no_bid():
    """Asks are complements of the opposite side's best bid."""
    b = OrderBook()
    b.load_snapshot([["0.02", "100"], ["0.03", "50"]], [["0.88", "10"], ["0.96", "200"]], 1)
    q = b.quote()
    assert (q.yes_bid, q.yes_ask, q.yes_ask_size) == (0.03, 0.04, 200)
    assert (q.no_bid, q.no_ask, q.no_ask_size) == (0.96, 0.97, 50)
    assert q.spread == 0.01


def test_delta_removes_level():
    """A delta that empties a level removes it."""
    b = OrderBook()
    b.load_snapshot([], [["0.96", "200"]], 1)
    b.apply_delta("no", 0.96, -200, 2)
    assert b.quote().yes_ask is None and b.ts_ms == 2


def test_from_rest_reads_both_shapes():
    """Fixed-point dollars and legacy integer cents parse to the same book."""
    a = OrderBook.from_rest({"orderbook_fp": {"yes_dollars": [["0.40", "5"]], "no_dollars": [["0.55", "7"]]}})
    b = OrderBook.from_rest({"orderbook": {"yes": [[40, 5]], "no": [[55, 7]]}})
    assert a.quote() == b.quote()
    assert a.quote().yes_ask == 0.45


def test_legacy_one_cent_level_is_not_read_as_a_dollar():
    """A 1-cent bid in the cents shape stays 0.01."""
    b = OrderBook.from_rest({"orderbook": {"yes": [[1, 10]], "no": []}})
    assert b.quote().yes_bid == 0.01


def test_fillable_sweeps_levels_up_to_limit():
    """Sweeping stops at the limit price."""
    b = OrderBook()
    b.load_snapshot([], [["0.60", "3"], ["0.58", "4"], ["0.50", "100"]], 1)
    assert b.asks("yes") == [(0.4, 3.0), (0.42, 4.0), (0.5, 100.0)]
    n, cost = b.fillable("yes", 0.42)
    assert n == 7 and abs(cost - (0.4 * 3 + 0.42 * 4)) < 1e-9
