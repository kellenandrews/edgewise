"""Settlement reconciliation."""

import pytest

from edgewise.models import OrderResult
from edgewise.settlement import position_pnl, reconcile


@pytest.mark.parametrize("side,result,expected", [("yes", "yes", 6 * 0.6 - 0.1), ("yes", "no", -6 * 0.4 - 0.1),
                                                  ("no", "no", 6 * 0.6 - 0.1), ("yes", "void", -0.1)])
def test_position_pnl(side, result, expected):
    """Winners collect 1 - price per contract; losers lose the premium; both pay fees."""
    assert position_pnl(side, result, 6, 0.4, 0.1) == pytest.approx(expected)


def test_unfilled_rows_settle_flat():
    """No position, no profit or loss."""
    assert position_pnl("yes", "yes", 0, None, 0.0) == 0.0


def test_reconcile_waits_for_result_then_books_pnl(fake, ledger):
    """Open markets are skipped; resolved ones settle each row once."""
    row = ledger.record_intent(strategy="s", ticker="T-1", side="no", kind="take", mode="paper",
                               limit_price=0.3, count=10, status="pending")
    ledger.record_result(row, OrderResult(None, "paper", 10, 0, 0.3, 0.15), "filled")
    with fake.client() as c:
        assert reconcile(ledger, c) == []
        fake.results["T-1"] = {"ticker": "T-1", "status": "finalized", "result": "no"}
        out = reconcile(ledger, c)
        assert [(s.ticker, s.result) for s in out] == [("T-1", "no")]
        assert out[0].pnl == pytest.approx(10 * 0.7 - 0.15)
        assert reconcile(ledger, c) == []


def test_reconcile_refreshes_resting_live_orders(fake, ledger, creds):
    """A resting order that partly filled settles on what filled."""
    fake.orders["o9"] = {"order_id": "o9", "status": "canceled", "fill_count": "3", "remaining_count": "0",
                         "average_fill_price": "0.4", "taker_fees_dollars": "0", "maker_fees_dollars": "0.01"}
    row = ledger.record_intent(strategy="s", ticker="T-2", side="yes", kind="rest", mode="live",
                               limit_price=0.4, count=10, status="resting")
    ledger.record_result(row, OrderResult("o9", "resting", 0, 10, None, 0), "resting")
    fake.results["T-2"] = {"ticker": "T-2", "status": "finalized", "result": "yes"}
    with fake.client(creds) as c:
        out = reconcile(ledger, c)
    assert out[0].pnl == pytest.approx(3 * 0.6 - 0.01)


def test_voided_market_settles_as_void(fake, ledger):
    """A finalized market with no yes/no result is booked as void."""
    row = ledger.record_intent(strategy="s", ticker="T-3", side="yes", kind="take", mode="paper",
                               limit_price=0.5, count=2, status="pending")
    ledger.record_result(row, OrderResult(None, "paper", 2, 0, 0.5, 0.04), "filled")
    fake.results["T-3"] = {"ticker": "T-3", "status": "finalized", "result": ""}
    with fake.client() as c:
        out = reconcile(ledger, c)
    assert out[0].result == "void" and out[0].pnl == pytest.approx(-0.04)
