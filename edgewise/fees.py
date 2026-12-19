"""Kalshi fee math and fee-aware position sizing.

Kalshi charges a per-order trading fee of ``rate * C * P * (1 - P)``, rounded
up to the next cent, where ``C`` is the contract count and ``P`` the price in
dollars. Resting (maker) fills pay a quarter of the taker rate.
"""

from __future__ import annotations

import math

TAKER_RATE = 0.07
MAKER_RATE = 0.0175
_EPS = 1e-9


def _round_up_cent(x: float) -> float:
    return math.ceil(x * 100 - _EPS) / 100


def taker_fee(contracts: int, price: float) -> float:
    """Fee for one taker order.

    Args:
        contracts: Number of contracts in the order.
        price: Fill price in dollars, between 0 and 1.

    Returns:
        The fee in dollars, rounded up to the cent. Zero for empty orders.
    """
    if contracts <= 0:
        return 0.0
    return _round_up_cent(TAKER_RATE * contracts * price * (1.0 - price))


def maker_fee(contracts: int, price: float) -> float:
    """Fee for one resting order that was filled, rounded up to the cent.

    Args:
        contracts: Number of contracts filled.
        price: Fill price in dollars.

    Returns:
        The fee in dollars. Zero for empty orders.
    """
    if contracts <= 0:
        return 0.0
    return _round_up_cent(MAKER_RATE * contracts * price * (1.0 - price))


def breakeven_prob(price: float, contracts: int = 10) -> float:
    """Win probability at which a taker buy at ``price`` has zero expectation.

    Args:
        price: Purchase price in dollars.
        contracts: Order size, which matters because of per-order rounding.

    Returns:
        ``price`` plus the per-contract fee.

    Raises:
        ValueError: If ``contracts`` is not positive.
    """
    if contracts <= 0:
        raise ValueError("contracts must be positive")
    return price + taker_fee(contracts, price) / contracts


def contracts_for(dollars: float, price: float, *, include_fee: bool = True, maker: bool = False) -> int:
    """Largest whole number of contracts whose cost fits in ``dollars``.

    Uses an epsilon-tolerant division so that, for example, $5.00 at $0.10
    buys 50 contracts rather than the 49 that ``5.0 // 0.1`` returns.

    Args:
        dollars: Spending limit, including fees when ``include_fee`` is set.
        price: Price per contract in dollars.
        include_fee: Whether the fee must also fit inside ``dollars``.
        maker: Size against the maker fee instead of the taker fee.

    Returns:
        A non-negative contract count.
    """
    if dollars <= 0 or price <= 0:
        return 0
    n = max(0, math.floor(dollars / price + _EPS))
    if not include_fee:
        return n
    fee = maker_fee if maker else taker_fee
    while n > 0 and n * price + fee(n, price) > dollars + _EPS:
        n -= 1
    return n


def order_cost(contracts: int, price: float, *, maker: bool = False) -> float:
    """Total cash outlay for an order: premium plus fee.

    Args:
        contracts: Number of contracts.
        price: Price per contract in dollars.
        maker: Whether the maker fee applies.

    Returns:
        Premium plus fee, in dollars.
    """
    fee = maker_fee if maker else taker_fee
    return contracts * price + fee(contracts, price)
