"""Paper and live order execution.

Both executors expose the same ``execute`` method, so the runner does not
branch on mode. The paper executor fills takes against the displayed book at
the levels a real sweep would consume; it does not simulate maker fills, so
paper resting orders never open a position.
"""

from __future__ import annotations

from typing import Protocol

from .book import OrderBook
from .client import KalshiClient
from .fees import taker_fee
from .models import Market, OrderResult, Signal


def take_status(filled: float, count: int) -> str:
    """Ledger status for an immediate-or-cancel order."""
    if filled >= count:
        return "filled"
    return "filled_partial" if filled > 0 else "unfilled"


def rest_status(result: OrderResult) -> str:
    """Ledger status for a resting order right after placement or on refresh."""
    if result.status in ("canceled", "cancelled", "executed", "expired") or result.remaining <= 0:
        if result.filled > 0:
            return "filled"
        return "rejected" if result.status not in ("canceled", "cancelled", "expired") else "canceled"
    return "partial" if result.filled > 0 else "resting"


class Executor(Protocol):
    """Sends one sized order and reports the outcome."""

    mode: str

    def execute(self, signal: Signal, count: int, book: OrderBook, market: Market, client_order_id: str) -> tuple[OrderResult, str]:
        """Execute ``count`` contracts of ``signal``.

        Returns:
            The order result and the ledger status to record.
        """
        ...


class PaperExecutor:
    """Simulates takes against the current order book."""

    mode = "paper"

    def execute(self, signal: Signal, count: int, book: OrderBook, market: Market, client_order_id: str) -> tuple[OrderResult, str]:
        """Fill a take by sweeping ask levels up to the limit price.

        Args:
            signal: The signal being executed.
            count: Contracts requested.
            book: Book used for the simulated fill.
            market: Market listing (unused, kept for interface parity).
            client_order_id: Idempotency key (unused on paper).

        Returns:
            Simulated result and status.
        """
        if signal.kind == "rest":
            return OrderResult(None, "paper", 0.0, float(count), None, 0.0), "paper_rest"
        filled = 0.0
        cost = 0.0
        for price, size in book.asks(signal.side):
            if price > signal.limit_price + 1e-9 or filled >= count:
                break
            take = min(size, count - filled)
            filled += take
            cost += take * price
        filled = float(int(filled))
        avg = round(cost / filled, 4) if filled > 0 else None
        fee = taker_fee(int(filled), avg) if avg is not None else 0.0
        result = OrderResult(None, "paper", filled, 0.0, avg, fee)
        return result, take_status(filled, count)


class LiveExecutor:
    """Places real orders through the Kalshi API.

    Args:
        client: An authenticated client.
    """

    mode = "live"

    def __init__(self, client: KalshiClient) -> None:
        if not client.authenticated:
            raise RuntimeError("live execution needs an authenticated client")
        self.client = client

    def execute(self, signal: Signal, count: int, book: OrderBook, market: Market, client_order_id: str) -> tuple[OrderResult, str]:
        """Place an IOC take or a post-only resting bid.

        Resting orders expire at the market's close time. When the exchange
        reports a fill without an average price, the limit price is recorded
        instead, which overstates cost rather than understating it.

        Args:
            signal: The signal being executed.
            count: Contracts to buy.
            book: Unused; kept for interface parity.
            market: Market listing, used for the resting order's expiry.
            client_order_id: Idempotency key sent with the order.

        Returns:
            The exchange result and the ledger status.
        """
        if signal.kind == "take":
            r = self.client.place_order(
                signal.ticker, signal.side, count, signal.limit_price,
                time_in_force="immediate_or_cancel", client_order_id=client_order_id,
            )
            r = _with_price_fallback(r, signal.limit_price)
            return r, take_status(r.filled, count)
        r = self.client.place_order(
            signal.ticker, signal.side, count, signal.limit_price,
            time_in_force="good_till_canceled", post_only=True,
            expiration_s=(market.close_ms // 1000) if market.close_ms else None,
            client_order_id=client_order_id,
        )
        r = _with_price_fallback(r, signal.limit_price)
        return r, rest_status(r)


def _with_price_fallback(r: OrderResult, limit: float) -> OrderResult:
    if r.filled > 0 and r.avg_price is None:
        return OrderResult(r.order_id, r.status, r.filled, r.remaining, limit, r.fee)
    return r
