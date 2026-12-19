"""Budget windows and position-size limits.

All limits are enforced by the runner, not by strategies, so a strategy bug
cannot exceed them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .fees import contracts_for


def budget_day_start_ms(now_ms: int, tz: str = "UTC", reset_hour: int = 0) -> int:
    """Start of the budget day containing ``now_ms``.

    The budget day begins at ``reset_hour`` local time in ``tz``. The start is
    computed from the local calendar date, then converted back to UTC, so DST
    transitions shift the wall-clock reset correctly instead of drifting by an
    hour.

    Args:
        now_ms: Current time in epoch milliseconds.
        tz: IANA time zone name.
        reset_hour: Local hour (0-23) at which the day rolls over.

    Returns:
        Epoch milliseconds of the most recent reset at or before ``now_ms``.
    """
    zone = ZoneInfo(tz)
    now = datetime.fromtimestamp(now_ms / 1000, zone)
    day = now.date()
    start = datetime(day.year, day.month, day.day, reset_hour, tzinfo=zone)
    if now < start:
        prev = day - timedelta(days=1)
        start = datetime(prev.year, prev.month, prev.day, reset_hour, tzinfo=zone)
    return int(start.timestamp() * 1000)


@dataclass(frozen=True)
class RiskLimits:
    """Hard caps applied to every order.

    Attributes:
        daily_budget: Dollars, fees included, per budget day. ``inf`` for
            unlimited paper runs.
        per_market_cap: Dollars per market across the budget day; 0 disables.
        max_orders_per_run: Orders the runner may send in one run.
        one_position_per_market: Skip markets the strategy already holds.
    """

    daily_budget: float
    per_market_cap: float = 0.0
    max_orders_per_run: int = 20
    one_position_per_market: bool = True


class BudgetGuard:
    """Tracks the room left in the current budget day during one run.

    Args:
        limits: The caps to enforce.
        committed: Dollars already committed today, from the ledger.
        balance: Account cash, or None in paper mode. The effective budget
            is never larger than the cash actually available.
    """

    def __init__(self, limits: RiskLimits, committed: float, balance: float | None = None) -> None:
        self.limits = limits
        cap = limits.daily_budget
        if balance is not None:
            cap = min(cap, committed + max(balance, 0.0))
        self.room = max(0.0, cap - committed)
        self.orders_sent = 0

    def can_send(self) -> bool:
        """True while the per-run order cap has not been reached."""
        return self.orders_sent < self.limits.max_orders_per_run

    def size(
        self,
        price: float,
        *,
        available: float | None = None,
        market_committed: float = 0.0,
        signal_cap: float | None = None,
        maker: bool = False,
    ) -> int:
        """Contracts affordable at ``price`` under every applicable cap.

        Args:
            price: Limit price in dollars.
            available: Contracts on offer; None for resting orders.
            market_committed: Dollars already committed to this market.
            signal_cap: The strategy's own dollar cap for this signal.
            maker: Size against the maker fee.

        Returns:
            A non-negative contract count.
        """
        dollars = self.room
        if self.limits.per_market_cap > 0:
            dollars = min(dollars, self.limits.per_market_cap - market_committed)
        if signal_cap is not None:
            dollars = min(dollars, signal_cap)
        if dollars <= 0 or not math.isfinite(price):
            return 0
        if math.isinf(dollars):
            return int(available) if available is not None else 0
        n = contracts_for(dollars, price, maker=maker)
        if available is not None:
            n = min(n, int(available))
        return max(0, n)

    def spend(self, dollars: float) -> None:
        """Deduct committed dollars and count one sent order."""
        self.room = max(0.0, self.room - dollars)
        self.orders_sent += 1
