"""Plain data types shared by the client, strategies and runner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

Side = Literal["yes", "no"]
OrderKind = Literal["take", "rest"]


def parse_ts_ms(value: str | None) -> int | None:
    """Convert an ISO-8601 timestamp to epoch milliseconds.

    Naive timestamps are treated as UTC.

    Args:
        value: Timestamp such as ``2026-01-02T15:00:00Z``, or None.

    Returns:
        Milliseconds since the epoch, or None when ``value`` is empty.
    """
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _f(m: dict[str, Any], *keys: str) -> float | None:
    for k in keys:
        v = m.get(k)
        if v not in (None, ""):
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
    return None


@dataclass(frozen=True)
class Market:
    """A snapshot of one Kalshi market as listed by ``GET /markets``.

    Attributes:
        ticker: Market ticker.
        series: Series ticker the market belongs to.
        status: Market status string.
        close_ms: Close time in epoch milliseconds, or None.
        yes_bid: Best YES bid in dollars, or None.
        yes_ask: Best YES ask in dollars, or None.
        strike: Floor strike for ladder markets, or None.
        result: ``"yes"``/``"no"`` once settled, else an empty string.
        raw: The unmodified API object, for strategies that need more fields.
    """

    ticker: str
    series: str = ""
    status: str = ""
    close_ms: int | None = None
    yes_bid: float | None = None
    yes_ask: float | None = None
    strike: float | None = None
    result: str = ""
    raw: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_api(cls, m: dict[str, Any], series: str = "") -> "Market":
        """Build a market from an API object.

        Prices are read from the ``*_dollars`` fields when present and from
        the legacy integer-cent fields otherwise.

        Args:
            m: One element of the ``markets`` array.
            series: Series ticker to record if the object lacks one.

        Returns:
            The parsed market.
        """
        yb = _f(m, "yes_bid_dollars")
        ya = _f(m, "yes_ask_dollars")
        if yb is None and m.get("yes_bid") is not None:
            yb = float(m["yes_bid"]) / 100
        if ya is None and m.get("yes_ask") is not None:
            ya = float(m["yes_ask"]) / 100
        return cls(
            ticker=m["ticker"],
            series=m.get("series_ticker") or series or m["ticker"].split("-", 1)[0],
            status=(m.get("status") or "").lower(),
            close_ms=parse_ts_ms(m.get("close_time")),
            yes_bid=yb if yb and yb > 0 else None,
            yes_ask=ya if ya and ya < 1 else None,
            strike=_f(m, "floor_strike"),
            result=(m.get("result") or "").lower(),
            raw=m,
        )

    def hours_to_close(self, now_ms: int) -> float | None:
        """Hours from ``now_ms`` until the market closes, or None if unknown."""
        if self.close_ms is None:
            return None
        return (self.close_ms - now_ms) / 3_600_000


@dataclass(frozen=True)
class Signal:
    """A strategy's request to hold one side of one market.

    The runner turns a signal into an order after applying risk limits.

    Attributes:
        ticker: Market to trade.
        side: ``"yes"`` or ``"no"``.
        limit_price: Worst price the strategy accepts, in dollars.
        kind: ``"take"`` for an immediate-or-cancel order, ``"rest"`` for a
            post-only limit order that rests until the market closes.
        max_dollars: Optional dollar cap for this signal, applied on top of
            the runner's budget and per-market cap.
        reason: Short human-readable label recorded in the ledger.
        score: Ordering key; higher scores are funded first.
    """

    ticker: str
    side: Side
    limit_price: float
    kind: OrderKind = "take"
    max_dollars: float | None = None
    reason: str = ""
    score: float = 0.0

    def __post_init__(self) -> None:
        if self.side not in ("yes", "no"):
            raise ValueError(f"side must be 'yes' or 'no', got {self.side!r}")
        if self.kind not in ("take", "rest"):
            raise ValueError(f"kind must be 'take' or 'rest', got {self.kind!r}")
        if not 0.0 < self.limit_price < 1.0:
            raise ValueError(f"limit_price must be strictly between 0 and 1, got {self.limit_price}")


@dataclass(frozen=True)
class OrderResult:
    """Normalised response to an order placement or lookup.

    Attributes:
        order_id: Exchange order id, or None for simulated orders.
        status: Exchange status, e.g. ``executed``, ``resting``, ``canceled``.
        filled: Contracts filled so far.
        remaining: Contracts still resting.
        avg_price: Average fill price for our side, or None if nothing filled.
        fee: Fees paid so far, in dollars.
    """

    order_id: str | None
    status: str
    filled: float
    remaining: float
    avg_price: float | None
    fee: float
