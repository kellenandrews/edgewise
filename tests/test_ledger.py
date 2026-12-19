"""Ledger accounting."""

from edgewise.fees import taker_fee
from edgewise.models import OrderResult


def _intent(ledger, ticker="T-1", status="pending", kind="take", mode="live", count=10, price=0.4):
    return ledger.record_intent(strategy="s", ticker=ticker, side="yes", kind=kind, mode=mode,
                                limit_price=price, count=count, status=status, ts_ms=1000)


def test_uncertain_orders_count_at_worst_case(ledger):
    """Pending and errored sends reserve full size plus fee."""
    _intent(ledger, "A", "pending")
    _intent(ledger, "B", "error")
    worst = 10 * 0.4 + taker_fee(10, 0.4)
    assert ledger.committed_since("s", "live", 0) == round(2 * worst, 4)


def test_fills_count_at_actual_cost_and_rejects_are_free(ledger):
    """A partial fill costs what filled; a rejection costs nothing."""
    r = _intent(ledger, "A")
    ledger.record_result(r, OrderResult("o1", "executed", 4, 0, 0.38, 0.07), "filled_partial")
    _intent(ledger, "B", "rejected")
    assert ledger.committed_since("s", "live", 0) == round(4 * 0.38 + 0.07, 4)
    assert ledger.committed_since("s", "paper", 0) == 0


def test_holds_allows_retry_after_unfilled(ledger):
    """An unfilled IOC does not block a retry; a fill or a resting order does."""
    _intent(ledger, "A", "unfilled")
    assert not ledger.holds("s", "live", "A")
    _intent(ledger, "B", "resting", kind="rest")
    assert ledger.holds("s", "live", "B")
    r = _intent(ledger, "C")
    ledger.record_result(r, OrderResult("o", "executed", 1, 0, 0.4, 0.01), "filled_partial")
    assert ledger.holds("s", "live", "C")
    ledger.settle(r, "yes", 0.59)
    assert not ledger.holds("s", "live", "C")
