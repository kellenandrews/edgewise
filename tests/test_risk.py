"""Budget windows and sizing caps."""

from datetime import datetime
from zoneinfo import ZoneInfo

from edgewise.fees import order_cost
from edgewise.risk import BudgetGuard, RiskLimits, budget_day_start_ms

NY = ZoneInfo("America/New_York")


def _ms(*a: int) -> int:
    return int(datetime(*a, tzinfo=NY).timestamp() * 1000)


def test_budget_day_rolls_at_local_hour():
    """Before the reset hour the window starts the previous day."""
    assert budget_day_start_ms(_ms(2026, 6, 10, 9, 0), "America/New_York", 6) == _ms(2026, 6, 10, 6, 0)
    assert budget_day_start_ms(_ms(2026, 6, 10, 5, 59), "America/New_York", 6) == _ms(2026, 6, 9, 6, 0)


def test_budget_day_across_dst_change():
    """The day after a DST change still resets at the local wall-clock hour."""
    start = budget_day_start_ms(_ms(2026, 11, 1, 12, 0), "America/New_York", 6)
    assert datetime.fromtimestamp(start / 1000, NY).hour == 6
    assert budget_day_start_ms(_ms(2026, 3, 8, 3, 30), "America/New_York", 0) == _ms(2026, 3, 8, 0, 0)


def test_guard_respects_budget_balance_and_caps():
    """Sizing obeys the tightest of room, balance, market cap and signal cap."""
    g = BudgetGuard(RiskLimits(daily_budget=50, per_market_cap=20), committed=10, balance=15)
    assert g.room == 15
    n = g.size(0.5, available=1000)
    assert order_cost(n, 0.5) <= 15
    assert g.size(0.5, available=1000, market_committed=18) <= 4
    assert g.size(0.5, available=1000, signal_cap=1.0) == 1
    assert g.size(0.5, available=3) == 3


def test_guard_spend_and_order_cap():
    """Spending shrinks room; the per-run order cap stops sends."""
    g = BudgetGuard(RiskLimits(daily_budget=10, max_orders_per_run=1), committed=0)
    g.spend(9.5)
    assert g.room == 0.5 and not g.can_send()
    assert g.size(0.6, available=10) == 0
