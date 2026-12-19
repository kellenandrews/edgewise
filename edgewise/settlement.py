"""Settlement reconciliation.

Matches every unsettled ledger row against the market's published result and
books realised profit and loss. Live rows are first refreshed from the
exchange so that partial fills on resting orders are accounted at what
actually filled, never at what was requested.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import httpx

from .client import KalshiClient, parse_order
from .ledger import OPEN, UNCERTAIN, Ledger, OrderRow
from .execution import rest_status, take_status
from .models import Market

VOID_STATES = ("settled", "finalized")


@dataclass(frozen=True)
class Settled:
    """One settled ledger row."""

    row_id: int
    ticker: str
    side: str
    result: str
    pnl: float


def position_pnl(side: str, result: str, filled: float, avg_price: float | None, fee: float) -> float:
    """Realised profit and loss of a filled position at settlement.

    Args:
        side: Side held, ``"yes"`` or ``"no"``.
        result: Market result, ``"yes"``, ``"no"`` or ``"void"``.
        filled: Contracts held.
        avg_price: Average price paid per contract.
        fee: Fees paid, in dollars.

    Returns:
        Profit in dollars. Voided markets return the premium, so only the
        fee is lost.
    """
    if filled <= 0 or avg_price is None:
        return 0.0
    if result == "void":
        return -fee
    payout = 1.0 if result == side else 0.0
    return (payout - avg_price) * filled - fee


def refresh_order(ledger: Ledger, client: KalshiClient, row: OrderRow) -> OrderRow:
    """Pull the current fill state of one live order into the ledger.

    Args:
        ledger: The ledger to update.
        client: Authenticated client.
        row: The ledger row; must carry an ``order_id``.

    Returns:
        The row as it now stands.
    """
    if not row.order_id:
        return row
    o = client.order(row.order_id)
    if not o:
        return row
    r = parse_order(o, row.side)
    if r.filled > 0 and r.avg_price is None:
        r = type(r)(r.order_id, r.status, r.filled, r.remaining, row.limit_price, r.fee)
    status = rest_status(r) if row.kind == "rest" else take_status(r.filled, row.count)
    ledger.record_result(row.id, r, status)
    return OrderRow(row.id, row.strategy, row.ticker, row.side, row.kind, row.mode, row.limit_price,
                    row.count, row.order_id, status, r.filled, r.avg_price, r.fee)


def refresh_open_orders(ledger: Ledger, client: KalshiClient, strategy: str, log: Callable[[str, str], None]) -> None:
    """Refresh every resting or uncertain live order of a strategy.

    Errors are logged per order and do not stop the others.
    """
    for row in ledger.open_live_orders(strategy):
        try:
            refresh_order(ledger, client, row)
        except httpx.HTTPError as e:
            log("warn", f"refresh {row.order_id}: {type(e).__name__}: {e}")


def reconcile(
    ledger: Ledger,
    client: KalshiClient,
    strategy: str | None = None,
    log: Callable[[str, str], None] = lambda level, msg: None,
) -> list[Settled]:
    """Settle every unreconciled row whose market has a final result.

    Args:
        ledger: The ledger.
        client: Client used to read market results and, when authenticated,
            live order state.
        strategy: Restrict to one strategy; None settles all.
        log: Callback for warnings.

    Returns:
        The rows settled in this call.
    """
    rows = ledger.unreconciled(strategy)
    by_ticker: dict[str, list[OrderRow]] = {}
    for r in rows:
        by_ticker.setdefault(r.ticker, []).append(r)
    out: list[Settled] = []
    for ticker, group in by_ticker.items():
        try:
            m: Market = client.market(ticker)
        except httpx.HTTPError as e:
            log("warn", f"market {ticker}: {type(e).__name__}: {e}")
            continue
        if m.result in ("yes", "no"):
            result = m.result
        elif m.status in VOID_STATES:
            result = "void"
        else:
            continue
        for row in group:
            if row.mode == "live" and (row.status in OPEN or row.status in UNCERTAIN):
                if row.order_id and client.authenticated:
                    try:
                        row = refresh_order(ledger, client, row)
                    except httpx.HTTPError as e:
                        log("warn", f"refresh {row.order_id}: {type(e).__name__}: {e}")
                        continue
                elif not row.order_id:
                    log("warn", f"row {row.id} {ticker}: outcome of send unknown and no order id; settled at 0, check the account")
            pnl = position_pnl(row.side, result, row.filled, row.avg_price, row.fee)
            ledger.settle(row.id, result, pnl)
            out.append(Settled(row.id, ticker, row.side, result, round(pnl, 4)))
    return out
